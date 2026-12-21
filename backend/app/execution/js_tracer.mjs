// CodeLens AI - execution tracer runtime for JavaScript (Node.js).
//
// Runs in its own Node process, started by js_trace.py:
//
//     node js_tracer.mjs <payload.json>
//
// payload: {"code": str, "stdin": str, "lines": [str], "max_events": int, "deadline": float (seconds),
//           "max_output": int, "interactive": bool, "out_path": str, "result_path": str,
//           "script": str (name of the learner's script, default "main.js"),
//           "sources": [str] (text of the project's other scripts; the files themselves are
//                             already in the working directory)}
//
// The file plays two roles in that one process.
//
// * MAIN THREAD - the learner's program runs here, as a classic script (CommonJS style).  The main
//   thread also holds the value serialiser (it needs the live objects) and the stand-ins for
//   stdout / stderr / stdin.  Everything printed goes straight to <out_path>, unbuffered.
// * WORKER THREAD - drives V8's debugger over `inspector.Session.connectToMainThread()`.  It puts a
//   breakpoint on every break location of the learner's script (never on Node's own code), and at
//   each pause turns the call stack into the events the Python tracer (tracer_runtime.py) produces:
//   line / call / return / exception, each with a snapshot of the variables.  The worker owns the
//   event list, so it can still write the result when the main thread is stuck in an endless loop.
//
// Only standard Node modules are used.
import { Worker, isMainThread, parentPort, workerData } from 'node:worker_threads';
import inspector from 'node:inspector';
import fs from 'node:fs';
import { createRequire } from 'node:module';

const DEFAULT_SCRIPT = 'main.js';            // name of the learner's script when the payload gives none
const OUT = 0, INP = 1, TRUNC = 2, ACK = 3;  // slots of the shared Int32Array

const MAX_ITEMS = 60;        // container elements serialised per value
const MAX_DEPTH = 4;         // nesting depth of plain containers
const MAX_CHAIN = 40;        // how far linked objects are followed
const MAX_NODES = 160;       // objects and containers serialised for one variable
const MAX_REPR = 160;        // characters of text kept per value
const FULL_STACK_DEPTH = 6;  // frames whose variables are all captured at every event
const MAX_USER_DEPTH = 150;  // deepest call stack that is still traced step by step

// Line terminators as V8 counts them: LF, CR, CRLF and the two Unicode separators.
const LS = String.fromCharCode(0x2028);
const PS = String.fromCharCode(0x2029);
const LINE_BREAK = new RegExp('\\r\\n|[\\n\\r' + LS + PS + ']');

if (isMainThread) runProgram();
else driveDebugger().catch((err) => workerCrash(err));

// ===================================================================== main thread
function runProgram() {
  // Modules only this thread needs (the debugger thread starts faster without them).
  const load = createRequire(import.meta.url);
  const path = load('node:path');
  const { Readable } = load('node:stream');
  const { types: utilTypes } = load('node:util');

  // Everything below runs in the same JavaScript world as the learner's program, which is free to
  // replace built-ins (`Array.prototype.includes = ...` is a classic exercise).  So the functions
  // the tracer needs are taken now, and its own code never goes through a prototype afterwards -
  // otherwise the learner's replacement would run, and be traced, on the tracer's behalf.
  const uncurry = (fn) => Function.prototype.call.bind(fn);
  const reflectApply = Reflect.apply;
  const stringify = JSON.stringify;
  const parseJson = JSON.parse;
  const getDescriptor = Object.getOwnPropertyDescriptor;
  const defineProperty = Object.defineProperty;
  const getNames = Object.getOwnPropertyNames;
  const getProto = Object.getPrototypeOf;
  const objectKeys = Object.keys;
  const newDict = () => Object.create(null);
  const objectProto = Object.prototype;
  const isArray = Array.isArray;
  const isInteger = Number.isInteger;
  const objectIs = Object.is;
  const atomicsStore = Atomics.store;
  const atomicsWait = Atomics.wait;
  const fnToString = uncurry(Function.prototype.toString);
  const strSlice = uncurry(String.prototype.slice);
  const strIncludes = uncurry(String.prototype.includes);
  const strIndexOf = uncurry(String.prototype.indexOf);
  const strCharCode = uncurry(String.prototype.charCodeAt);
  const strTrim = uncurry(String.prototype.trim);
  const strWellFormed = String.prototype.toWellFormed
    ? uncurry(String.prototype.toWellFormed)
    : (text) => text.replace(/[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/g, '?');   // Node < 20
  const reExec = uncurry(RegExp.prototype.exec);
  const mapEntries = uncurry(Map.prototype.entries);
  const mapSize = uncurry(getDescriptor(Map.prototype, 'size').get);
  const mapNext = uncurry(getProto(new Map().entries()).next);
  const setValues = uncurry(Set.prototype.values);
  const setSize = uncurry(getDescriptor(Set.prototype, 'size').get);
  const setNext = uncurry(getProto(new Set().values()).next);
  const weakGet = uncurry(WeakMap.prototype.get);
  const weakSet = uncurry(WeakMap.prototype.set);
  const dateISO = uncurry(Date.prototype.toISOString);
  const regexpSource = uncurry(getDescriptor(RegExp.prototype, 'source').get);
  const regexpFlags = uncurry(getDescriptor(RegExp.prototype, 'flags').get);
  const symbolDescription = uncurry(getDescriptor(Symbol.prototype, 'description').get);
  const bufferFrom = Buffer.from;
  const isEncoding = Buffer.isEncoding;
  const globalEval = eval;
  const nextTick = process.nextTick;
  const writeSync = fs.writeSync;
  const realReadFileSync = fs.readFileSync;
  const realReadSync = fs.readSync;
  const { isProxy, isMap, isSet, isDate, isRegExp, isPromise, isNativeError, isArgumentsObject,
    isTypedArray, isGeneratorObject, isBoxedPrimitive } = utilTypes;
  const HEX = '0123456789abcdef';
  const proc = process;
  const realm = globalThis;
  const toText = String;
  const toNumber = Number;
  const soon = setImmediate;
  const Bytes = Uint8Array;

  const payload = parseJson(realReadFileSync(proc.argv[2], 'utf8'));
  const code = String(payload.code);
  const interactive = Boolean(payload.interactive);
  const maxOutput = Number(payload.max_output) || 60000;
  const stdinText = String(payload.stdin || '');
  const stdinLines = [];
  if (isArray(payload.lines)) for (let i = 0; i < payload.lines.length; i++) stdinLines[i] = String(payload.lines[i]);
  const scriptName = typeof payload.script === 'string' && payload.script ? payload.script : DEFAULT_SCRIPT;
  const projectSources = [];   // text of the project's other scripts (they run, but are not stepped through)
  if (isArray(payload.sources)) for (let i = 0; i < payload.sources.length; i++) projectSources[i] = String(payload.sources[i]);
  // console.log colours its output when FORCE_COLOR is set; the learner is shown plain text.
  delete process.env.FORCE_COLOR;
  const shared = new SharedArrayBuffer(32);
  const S = new Int32Array(shared);

  const has = (list, item) => {
    for (let i = 0; i < list.length; i++) if (list[i] === item) return true;
    return false;
  };
  const withItem = (list, item) => {
    const out = [];
    for (let i = 0; i < list.length; i++) out[i] = list[i];
    out[list.length] = item;
    return out;
  };
  const isHigh = (c) => c >= 0xD800 && c <= 0xDBFF;
  const isLow = (c) => c >= 0xDC00 && c <= 0xDFFF;
  function codePoints(s) {   // length as Python counts it
    let count = s.length;
    for (let i = 0; i + 1 < s.length; i++) {
      if (isHigh(strCharCode(s, i)) && isLow(strCharCode(s, i + 1))) { count--; i++; }
    }
    return count;
  }
  function firstCodePoints(s, limit) {
    let i = 0;
    for (let taken = 0; i < s.length && taken < limit; taken++) {
      i += i + 1 < s.length && isHigh(strCharCode(s, i)) && isLow(strCharCode(s, i + 1)) ? 2 : 1;
    }
    return strSlice(s, 0, i);
  }

  // ------------------------------------------------------------ output
  const outFd = fs.openSync(payload.out_path, 'w');
  let outSize = 0;
  function capture(chunk, encoding) {
    let text;
    if (typeof chunk === 'string') text = chunk;
    else if (chunk instanceof Bytes) {
      text = bufferFrom(chunk.buffer, chunk.byteOffset, chunk.byteLength)
        .toString(typeof encoding === 'string' && isEncoding(encoding) ? encoding : 'utf8');
    } else text = toText(chunk);
    if (!text) return;
    let count = codePoints(text);
    const room = maxOutput - outSize;
    if (room <= 0) { atomicsStore(S, TRUNC, 1); return; }
    if (count > room) {
      text = firstCodePoints(text, room);
      count = room;
      atomicsStore(S, TRUNC, 1);
    }
    writeSync(outFd, text);
    outSize += count;
    atomicsStore(S, OUT, outSize);  // read by the debugger thread at every pause
  }
  const hookOutput = (stream) => {
    stream.write = function write(chunk, encoding, callback) {
      capture(chunk, encoding);
      const done = typeof encoding === 'function' ? encoding : callback;
      if (typeof done === 'function') nextTick(done);
      return true;
    };
    try { defineProperty(stream, 'isTTY', { value: false, configurable: true, writable: true }); } catch { /* keep */ }
  };
  hookOutput(process.stdout);
  hookOutput(process.stderr);

  // ------------------------------------------------------------ input
  let lineIndex = 0;          // stdin lines handed to the program so far
  let starved = false;        // the program asked for a line and none was left
  let syncBuffer = null;      // bytes not yet returned by fs.readSync(0, ...)
  let syncOffset = 0;
  let fakeStdin = null;
  let needsInput = false;
  const consumed = (n) => { lineIndex = n; atomicsStore(S, INP, n); };
  function remainingText() {
    if (lineIndex === 0) return stdinText;
    let text = '';
    for (let i = lineIndex; i < stdinLines.length; i++) text += stdinLines[i] + '\n';
    return text;
  }
  function askForInput() {
    // Interactive run, synchronous read, nothing left to read: stop exactly here, like input().
    needsInput = true;
    finalize();
  }

  class Stdin extends Readable {
    constructor() {
      super();
      this.fd = 0;
      this.isTTY = false;
      this.scheduled = false;
    }

    _read() {
      if (this.scheduled) return;
      this.scheduled = true;
      // One line per turn of the event loop, the way lines arrive from a keyboard.
      soon(() => {
        this.scheduled = false;
        if (this.destroyed) return;
        if (lineIndex < stdinLines.length) {
          const line = stdinLines[lineIndex];
          consumed(lineIndex + 1);
          this.push(bufferFrom(line + '\n', 'utf8'));
        } else if (interactive) {
          starved = true;       // no end-of-input: the learner may still type more
        } else {
          this.push(null);
        }
      });
    }

    setRawMode() { return this; }
    ref() { return this; }
    unref() { return this; }
  }
  defineProperty(process, 'stdin', {
    configurable: true,
    enumerable: true,
    get() { return (fakeStdin ??= new Stdin()); },
  });
  const stdinWaiting = () => fakeStdin !== null && starved && !fakeStdin.destroyed
    && fakeStdin.listenerCount('data') + fakeStdin.listenerCount('readable') > 0;

  fs.readFileSync = function readFileSync(target, options) {
    if (target !== 0 && target !== '/dev/stdin') return reflectApply(realReadFileSync, this, arguments);
    if (interactive && lineIndex >= stdinLines.length) askForInput();
    const text = remainingText();
    consumed(stdinLines.length);
    const encoding = typeof options === 'string' ? options : options && options.encoding;
    const bytes = bufferFrom(text, 'utf8');
    return encoding ? bytes.toString(encoding) : bytes;
  };
  fs.readSync = function readSync(fd, buffer, offsetOrOptions, length) {
    if (fd !== 0) return reflectApply(realReadSync, this, arguments);
    if (syncBuffer === null) { syncBuffer = bufferFrom(remainingText(), 'utf8'); syncOffset = 0; }
    if (syncOffset >= syncBuffer.length) {
      if (interactive) askForInput();
      return 0;
    }
    let offset = 0;
    let wanted = buffer.byteLength;
    if (typeof offsetOrOptions === 'number') {
      offset = offsetOrOptions;
      wanted = typeof length === 'number' ? length : buffer.byteLength - offset;
    } else if (offsetOrOptions && typeof offsetOrOptions === 'object') {
      offset = offsetOrOptions.offset ?? 0;
      wanted = offsetOrOptions.length ?? buffer.byteLength - offset;
    }
    const left = syncBuffer.length - syncOffset;
    const count = wanted < 0 ? 0 : (wanted < left ? wanted : left);
    const view = bufferFrom(buffer.buffer, buffer.byteOffset, buffer.byteLength);
    syncBuffer.copy(view, offset, syncOffset, syncOffset + count);
    let reached = lineIndex;
    for (let i = syncOffset; i < syncOffset + count; i++) if (syncBuffer[i] === 10) reached++;
    syncOffset += count;
    if (syncOffset >= syncBuffer.length || reached > stdinLines.length) reached = stdinLines.length;
    if (reached !== lineIndex) consumed(reached);
    return count;
  };

  // ------------------------------------------------------------ what a script expects from Node
  const moduleNames = new WeakMap();   // what require() returned for a Node module -> its name
  const builtinNames = newDict();
  {
    const names = load('node:module').builtinModules;
    for (let i = 0; i < names.length; i++) builtinNames[names[i]] = true;
  }
  const userFile = path.join(process.cwd(), scriptName);
  const baseRequire = createRequire(userFile);
  const userRequire = function require(id) {
    const loaded = baseRequire(id);
    // `const fs = require('fs')` is shown as the module it is, not as an object with a hundred
    // entries.  What a file of the learner's own project exports is shown like any other value.
    if (loaded !== null && typeof loaded === 'object' && typeof id === 'string') {
      const name = strIndexOf(id, 'node:') === 0 ? strSlice(id, 5) : id;
      try {
        if (name in builtinNames && weakGet(moduleNames, loaded) === undefined) weakSet(moduleNames, loaded, name);
      } catch { /* keep */ }
    }
    return loaded;
  };
  userRequire.resolve = baseRequire.resolve;
  userRequire.cache = baseRequire.cache;
  const userModule = { id: '.', path: process.cwd(), exports: {}, filename: userFile, loaded: false, children: [], paths: [] };
  userRequire.main = userModule;
  const provide = (name, value) => defineProperty(globalThis, name, { value, writable: true, configurable: true, enumerable: false });
  provide('require', userRequire);
  provide('module', userModule);
  provide('exports', userModule.exports);
  provide('__filename', userFile);
  provide('__dirname', process.cwd());

  // Names the program adds to the global object are its top-level `var`s, function declarations and
  // undeclared assignments.  Everything that is there now belongs to Node.
  const ACCESSOR = {};
  const baseline = newDict();
  const redefinable = [];   // Node globals the program might redefine (`function fetch() {}`)
  {
    const names = getNames(globalThis);
    for (let i = 0; i < names.length; i++) {
      const name = names[i];
      const d = getDescriptor(globalThis, name);
      baseline[name] = d && 'value' in d ? d.value : ACCESSOR;
      // only names that the program's text declares can be redefined by it
      if (/^[A-Za-z_$][\w$]*$/.test(name)
          && new RegExp('(?:function\\*?|var|class)\\s+' + name.replace(/\$/g, '\\$') + '(?![\\w$])').test(code)) {
        redefinable[redefinable.length] = name;
      }
    }
  }

  // ------------------------------------------------------------ values
  const ids = new WeakMap();
  let nextId = 1;
  let budget = MAX_NODES;
  const userCtors = new WeakMap();
  const classFlags = new WeakMap();
  const CLASS_SOURCE = /^class[\s{]/;

  const oid = (obj) => {
    let id = weakGet(ids, obj);
    if (id === undefined) { id = nextId++; weakSet(ids, obj, id); }
    return id;
  };
  function short(text, limit = MAX_REPR) {
    if (text.length > limit) {
      let end = limit - 1;
      if (isHigh(strCharCode(text, end - 1))) end--;   // never cut a surrogate pair in half
      text = strSlice(text, 0, end) + '…';
    }
    return strWellFormed(text);
  }
  function pyRepr(s) {   // quoted the way Python's repr() quotes text
    const src = s.length > 400 ? strSlice(s, 0, 400) : s;
    const quote = strIncludes(src, "'") && !strIncludes(src, '"') ? '"' : "'";
    let out = quote;
    for (let i = 0; i < src.length; i++) {
      const ch = src[i];
      const c = strCharCode(src, i);
      if (ch === '\\') out += '\\\\';
      else if (ch === quote) out += '\\' + quote;
      else if (ch === '\n') out += '\\n';
      else if (ch === '\r') out += '\\r';
      else if (ch === '\t') out += '\\t';
      else if (c < 32 || c === 127) out += '\\x' + HEX[c >> 4] + HEX[c & 15];
      else out += ch;
    }
    return out + quote;
  }
  function dataProp(obj, key) {
    try {
      const d = getDescriptor(obj, key);
      return d && 'value' in d ? d.value : undefined;
    } catch { return undefined; }
  }
  function lookup(obj, key) {   // like obj[key], but never runs a getter
    for (let o = obj, hops = 0; o !== null && o !== undefined && hops < 20; hops++) {
      let d;
      try { d = getDescriptor(o, key); } catch { return undefined; }
      if (d) return 'value' in d ? d.value : undefined;
      try { o = getProto(o); } catch { return undefined; }
    }
    return undefined;
  }
  function fnName(fn) {
    const name = dataProp(fn, 'name');
    return typeof name === 'string' ? name : '';
  }
  function isClass(fn) {
    let flag = weakGet(classFlags, fn);
    if (flag === undefined) {
      try { flag = reExec(CLASS_SOURCE, fnToString(fn)) !== null; } catch { flag = false; }
      weakSet(classFlags, fn, flag);
    }
    return flag;
  }
  function isUserCtor(fn) {   // a class or constructor function written in the learner's program
    let flag = weakGet(userCtors, fn);
    if (flag === undefined) {
      try {
        const text = fnToString(fn);
        flag = text.length > 0 && !strIncludes(text, '[native code]') && strIncludes(code, text);
        // ... or in one of the other scripts of the learner's project
        for (let i = 0; !flag && text.length > 0 && i < projectSources.length; i++) flag = strIncludes(projectSources[i], text);
      } catch { flag = false; }
      weakSet(userCtors, fn, flag);
    }
    return flag;
  }

  function serialize(value) {   // one variable: fresh budget
    budget = MAX_NODES;
    try { return ser(value, 0, []); } catch {
      return { t: typeof value, r: '<unreadable>' };   // a value must never break the trace
    }
  }
  function ser(v, depth, seen) {
    switch (typeof v) {
      case 'undefined': return { t: 'NoneType', r: 'undefined' };
      case 'boolean': return { t: 'bool', r: v ? 'true' : 'false' };
      case 'number': return { t: isInteger(v) ? 'int' : 'float', r: objectIs(v, -0) ? '-0' : '' + v };
      case 'bigint': return { t: 'int', r: short('' + v) };
      case 'string': return { t: 'str', r: short(pyRepr(v)), len: codePoints(v) };
      case 'symbol': return { t: 'symbol', r: short('Symbol(' + (symbolDescription(v) ?? '') + ')') };
      case 'function': return { t: isClass(v) ? 'class' : 'function', r: short(fnName(v) || '<anonymous>') };
      default:
    }
    if (v === null) return { t: 'NoneType', r: 'null' };
    if (isProxy(v)) return { t: 'Proxy', r: '<Proxy>' };   // reading it would run the learner's traps
    const moduleName = weakGet(moduleNames, v);
    if (moduleName !== undefined) return { t: 'module', r: short(moduleName) };
    if (isArray(v) || isTypedArray(v) || isArgumentsObject(v)) return serList(v, depth, seen);
    if (isMap(v)) return serMap(v, depth, seen);
    if (isSet(v)) return serSet(v, depth, seen);
    if (isDate(v)) {
      let text;
      try { text = dateISO(v); } catch { text = 'Invalid Date'; }
      return { t: 'Date', r: text };
    }
    if (isRegExp(v)) return { t: 'RegExp', r: short('/' + regexpSource(v) + '/' + regexpFlags(v)) };
    if (isPromise(v)) return { t: 'Promise', r: 'Promise' };
    if (isGeneratorObject(v)) return { t: 'Generator', r: '<Generator>' };
    const proto = getProto(v);
    if (proto === null || proto === objectProto) return serDict(v, depth, seen);
    const ctor = dataProp(proto, 'constructor');
    const cls = typeof ctor === 'function' ? fnName(ctor) : '';
    if (typeof ctor === 'function' && isUserCtor(ctor)) return serInstance(v, cls || 'Object', seen);
    if (isNativeError(v)) {
      const message = lookup(v, 'message');
      return { t: cls || 'Error', r: short((cls || 'Error') + ': ' + (typeof message === 'string' ? message : '')) };
    }
    if (isBoxedPrimitive(v)) return { t: cls || 'Object', r: '<' + (cls || 'Object') + '>' };
    if (!cls) return serDict(v, depth, seen);   // Object.create(proto): show its own properties
    return { t: cls, r: short('<' + cls + '>') };
  }
  function stub(kind, id, size, seen, text) {
    const out = { t: kind, id, len: size, ref: true, r: text };
    if (!has(seen, id)) out.cut = true;   // left out because of a size limit, not because it repeats
    return out;
  }
  function serList(v, depth, seen) {
    const id = oid(v);
    const size = v.length >>> 0;
    if (depth >= MAX_DEPTH || has(seen, id) || budget <= 0) return stub('list', id, size, seen, '[...]');
    budget--;
    const trail = withItem(seen, id);
    const items = [];
    const shown = size < MAX_ITEMS ? size : MAX_ITEMS;
    let body = '';
    for (let i = 0; i < shown; i++) {
      items[i] = ser(v[i], depth + 1, trail);
      body += (i ? ', ' : '') + items[i].r;
    }
    if (size > shown) body += ', …';
    return { t: 'list', id, len: size, items, r: short('[' + body + ']') };
  }
  function serSet(v, depth, seen) {
    const id = oid(v);
    const size = setSize(v);
    if (depth >= MAX_DEPTH || has(seen, id) || budget <= 0) return stub('set', id, size, seen, '{...}');
    budget--;
    const trail = withItem(seen, id);
    const items = [];
    let body = '';
    const it = setValues(v);
    for (let step = setNext(it); !step.done && items.length < MAX_ITEMS; step = setNext(it)) {
      const item = ser(step.value, depth + 1, trail);
      body += (items.length ? ', ' : '') + item.r;
      items[items.length] = item;
    }
    if (size > items.length) body += ', …';
    return { t: 'set', id, len: size, items, r: short(size ? '{' + body + '}' : 'Set()') };
  }
  function entriesText(entries, size) {
    let body = '';
    for (let i = 0; i < entries.length; i++) body += (i ? ', ' : '') + entries[i][0].r + ': ' + entries[i][1].r;
    if (size > entries.length) body += ', …';
    return '{' + body + '}';
  }
  function serMap(v, depth, seen) {
    const id = oid(v);
    const size = mapSize(v);
    if (depth >= MAX_DEPTH || has(seen, id) || budget <= 0) return stub('dict', id, size, seen, '{...}');
    budget--;
    const trail = withItem(seen, id);
    const entries = [];
    const it = mapEntries(v);
    for (let step = mapNext(it); !step.done && entries.length < MAX_ITEMS; step = mapNext(it)) {
      entries[entries.length] = [ser(step.value[0], depth + 1, trail), ser(step.value[1], depth + 1, trail)];
    }
    return { t: 'dict', id, len: size, entries, r: short('Map(' + entriesText(entries, size) + ')') };
  }
  function readOwn(v, key, depth, trail) {
    let d;
    try { d = getDescriptor(v, key); } catch { d = undefined; }
    if (!d) return { t: 'NoneType', r: 'undefined' };
    if (!('value' in d)) return { t: 'getter', r: '<getter>' };   // never run the learner's getters
    return ser(d.value, depth, trail);
  }
  function serDict(v, depth, seen) {
    const id = oid(v);
    const keys = objectKeys(v);
    const size = keys.length;
    if (depth >= MAX_DEPTH || has(seen, id) || budget <= 0) return stub('dict', id, size, seen, '{...}');
    budget--;
    const trail = withItem(seen, id);
    const entries = [];
    const shown = size < MAX_ITEMS ? size : MAX_ITEMS;
    for (let i = 0; i < shown; i++) {
      entries[i] = [{ t: 'str', r: short(pyRepr(keys[i])), len: codePoints(keys[i]) }, readOwn(v, keys[i], depth + 1, trail)];
    }
    return { t: 'dict', id, len: size, entries, r: short(entriesText(entries, size)) };
  }
  function brief(a) {   // an object held by another object is written as Node(…)
    if (a.t === 'object' && a.attrs) return a.cls + '(…)';
    if (a.t === 'list' && a.items) {
      let nested = false;
      for (let i = 0; i < a.items.length; i++) if (a.items[i].t === 'object') nested = true;
      if (nested) {
        let text = '';
        for (let i = 0; i < a.items.length && i < 6; i++) text += (i ? ', ' : '') + brief(a.items[i]);
        return '[' + text + (a.items.length > 6 ? ', …' : '') + ']';
      }
    }
    return a.r;
  }
  function serInstance(v, cls, seen) {
    const id = oid(v);
    // Objects that point at each other (list nodes, tree nodes) are followed far deeper than nested
    // containers, so a whole linked list or tree is captured, not its first four nodes.
    if (seen.length >= MAX_CHAIN || has(seen, id) || budget <= 0) {
      const out = { t: 'object', cls, id, ref: true, r: short('<' + cls + '>') };
      if (!has(seen, id)) out.cut = true;
      return out;
    }
    budget--;
    const trail = withItem(seen, id);
    const attrs = newDict();
    let body = '';
    const keys = objectKeys(v);
    const shown = keys.length < MAX_ITEMS ? keys.length : MAX_ITEMS;
    for (let i = 0; i < shown; i++) {
      const value = readOwn(v, keys[i], 0, trail);   // container nesting is counted per object
      attrs[keys[i]] = value;
      body += (i ? ', ' : '') + keys[i] + '=' + brief(value);
    }
    if (isNativeError(v) && !('message' in attrs)) {
      const message = lookup(v, 'message');
      if (typeof message === 'string') {
        attrs.message = ser(message, 0, trail);
        body += (body ? ', ' : '') + 'message=' + attrs.message.r;
      }
    }
    return { t: 'object', cls, id, attrs, r: short(cls + '(' + body + ')') };
  }

  // ------------------------------------------------------------ frames
  const frameStates = [];           // frame id -> {hidden: {name: true} | null, known: {name: true}, names: [..]}
  const scriptNames = newDict();    // top-level let / const / class names seen so far
  let lastThrown;
  let hasThrown = false;

  // `vars` is a prototype-less object: variable name -> value.
  function addScope(vars, scope, remember) {
    let names;
    try { names = getNames(scope); } catch { return; }
    for (let i = 0; i < names.length; i++) {
      const name = names[i];
      if (remember) scriptNames[name] = true;
      let d;
      try { d = getDescriptor(scope, name); } catch {
        delete vars[name];   // declared with let / const but not initialised yet: not a variable so far
        continue;
      }
      if (d && 'value' in d) vars[name] = d.value;
    }
  }
  function addGlobals(vars) {
    const names = getNames(realm);
    for (let i = 0; i < names.length; i++) {
      if (names[i] in baseline) continue;
      const d = getDescriptor(realm, names[i]);
      if (d && 'value' in d) vars[names[i]] = d.value;
    }
    for (let i = 0; i < redefinable.length; i++) {
      const d = getDescriptor(realm, redefinable[i]);
      if (d && 'value' in d && d.value !== baseline[redefinable[i]]) vars[redefinable[i]] = d.value;
    }
  }
  function localsJson(fid, vars, params, carry, last) {
    let state = frameStates[fid];
    if (carry && state && state.prev) {
      // Stopped at a `return`: V8 no longer shows the variables of the blocks the statement is in.
      // The statement itself only computed the result, so they still hold what they held when it began.
      const before = getNames(state.prev);
      for (let i = 0; i < before.length; i++) if (!(before[i] in vars)) vars[before[i]] = state.prev[before[i]];
    }
    const current = getNames(vars);
    if (!state) {
      state = { hidden: null, known: newDict(), names: [], prev: null };
      frameStates[fid] = state;
      // First look at the frame: a `var` that is hoisted but not assigned yet is still undefined.
      // It appears as a variable when the program gives it a value, as a learner expects.
      for (let i = 0; i < current.length; i++) {
        const name = current[i];
        if (vars[name] === undefined && name !== 'this' && !(params && has(params, name))) {
          (state.hidden ??= newDict())[name] = true;
        }
      }
    }
    for (let i = 0; i < current.length; i++) {
      const name = current[i];
      if (state.hidden && name in state.hidden) {
        if (vars[name] === undefined) { delete vars[name]; continue; }
        delete state.hidden[name];
      }
      if (name in state.known) continue;
      state.known[name] = true;
      if (name === 'this') state.names = prepend(state.names, 'this');
      else state.names[state.names.length] = name;
    }
    let out = '';
    for (let i = 0; i < state.names.length; i++) {   // in order of creation
      const name = state.names[i];
      if (!(name in vars)) continue;
      out += (out ? ',' : '') + stringify(name) + ':' + stringify(serialize(vars[name]));
    }
    if (last) frameStates[fid] = undefined;   // the frame is returning: nothing more will be asked
    else state.prev = vars;
    return '{' + out + '}';
  }
  function prepend(list, item) {
    const out = [item];
    for (let i = 0; i < list.length; i++) out[i + 1] = list[i];
    return out;
  }
  function finalLocals() {
    // After the program ended there is no paused frame to read, so every top-level name is looked up.
    const vars = newDict();
    addGlobals(vars);
    const names = getNames(scriptNames);
    for (let i = 0; i < names.length; i++) {
      try { vars[names[i]] = globalEval(names[i]); } catch { /* never initialised */ }
    }
    return localsJson(0, vars, null, false, false);
  }
  function errorType(err) {
    const ctor = lookup(err, 'constructor');
    const cls = typeof ctor === 'function' ? fnName(ctor) : '';
    if (cls && cls !== 'Error' && cls !== 'Object') return cls;
    const name = lookup(err, 'name');
    return typeof name === 'string' && name ? name : 'Error';
  }
  function thrownInfo(value) {
    if (value !== null && typeof value === 'object') {
      const message = lookup(value, 'message');
      if (isNativeError(value) || typeof message === 'string') {
        return { type: errorType(value), msg: short(typeof message === 'string' ? message : '', 300) };
      }
    }
    return { type: 'Error', msg: short(typeof value === 'string' ? value : serialize(value).r, 300) };
  }

  const recorder = {
    apply: reflectApply,   // the debugger thread calls snap() through this, not through a prototype
    // spec: {"fr": [{"f": frame id, "s": number of scope objects, "t": 1 when `this` follows,
    //                "m": 1 for the top-level frame, "g": 1 when its last scope is the script scope,
    //                "p": [parameter names], "c": 1 to keep block variables at a `return`,
    //                "d": 1 when the frame is returning}], "r": 0|1, "x": 0|1}
    // followed by the scope objects of every frame (innermost first), the returned value and the
    // thrown value.  Returns one JSON text per frame, then the return value, then the exception.
    snap(specText) {
      const spec = parseJson(specText);
      const out = [];
      let at = 1;
      for (let i = 0; i < spec.fr.length; i++) {
        const fr = spec.fr[i];
        let text = '{}';
        try {
          const vars = newDict();
          if (fr.m) addGlobals(vars);
          for (let k = fr.s - 1; k >= 0; k--) addScope(vars, arguments[at + k], fr.g === 1 && k === fr.s - 1);
          if (fr.t) {
            const self = arguments[at + fr.s];
            if (self !== null && typeof self === 'object' && self !== realm) vars.this = self;
          }
          text = localsJson(fr.f, vars, fr.p || null, fr.c === 1, fr.d === 1);
        } catch { /* a value must never break the trace */ }
        at += fr.s + (fr.t ? 1 : 0);
        out[out.length] = text;
      }
      if (spec.r) out[out.length] = stringify(serialize(arguments[at++]));
      if (spec.x) {
        const thrown = arguments[at++];
        const info = thrownInfo(thrown);
        info.first = !(hasThrown && thrown === lastThrown);
        hasThrown = true;
        lastThrown = thrown;
        out[out.length] = stringify(info);
      }
      return out;
    },
    // The top-level code threw and nothing caught it.
    fail(err) {
      recordError(err, true);
      proc.exit(1);
    },
  };

  // ------------------------------------------------------------ the end of the run
  // A row of a stack trace that lies in the learner's script, e.g. "    at fact (main.js:3:12)".
  const STACK_ROW = new RegExp('^\\s*at (?:(.*?) \\()?' + scriptName.replace(/[^A-Za-z0-9_]/g, '\\$&') + ':(\\d+):(\\d+)\\)?\\s*$');
  const sourceLines = code.split(LINE_BREAK);
  let failure = null;
  let finalized = false;

  function splitLines(text) {
    const rows = [];
    let from = 0;
    for (let i = strIndexOf(text, '\n'); i !== -1; i = strIndexOf(text, '\n', from)) {
      rows[rows.length] = strSlice(text, from, i);
      from = i + 1;
    }
    rows[rows.length] = strSlice(text, from);
    return rows;
  }
  function recordError(err, topLevel) {
    if (failure) return;
    const info = thrownInfo(err);
    const frames = [];
    let stack;
    if (err !== null && typeof err === 'object') {
      // `stack` of a real Error is an accessor built into V8; anything else is only read as data.
      try { stack = isNativeError(err) ? err.stack : lookup(err, 'stack'); } catch { stack = undefined; }
    }
    if (typeof stack === 'string') {
      const rows = splitLines(stack);
      for (let i = rows.length - 1; i >= 0; i--) {   // outermost first, like a Python traceback
        const m = reExec(STACK_ROW, rows[i]);
        if (!m) continue;
        const line = toNumber(m[2]);
        let func = m[1] || '';
        if (strIndexOf(func, 'async ') === 0) func = strSlice(func, 6);
        if (strIndexOf(func, 'new ') === 0) func = strSlice(func, 4);
        for (let dot = strIndexOf(func, '.'); dot !== -1; dot = strIndexOf(func, '.')) func = strSlice(func, dot + 1);
        if (!func) func = frames.length === 0 && topLevel ? '<module>' : '<anonymous>';
        frames[frames.length] = { line, func, code: strTrim(sourceLines[line - 1] || '') };
      }
    }
    const shown = [];
    for (let i = frames.length > 12 ? frames.length - 12 : 0; i < frames.length; i++) shown[shown.length] = frames[i];
    failure = { type: info.type, message: short(info.msg, 400), traceback: shown,
      frames_total: frames.length, line: frames.length ? frames[frames.length - 1].line : null };
  }

  function finalize() {
    if (finalized) return;
    finalized = true;
    let status = failure ? 'error' : 'ok';
    if (!failure && (needsInput || (interactive && stdinWaiting()))) status = 'needs_input';
    let final = null;
    try { final = finalLocals(); } catch { /* keep the last snapshot */ }
    worker.postMessage({ type: 'done', status, error: failure, final });
    // The debugger thread writes the result and ends the process.
    atomicsWait(S, ACK, 0, 15000);
    proc.reallyExit(0);
  }

  const realEmit = proc.emit;
  proc.emit = function emit(name) {
    const result = reflectApply(realEmit, this, arguments);
    if (name === 'exit') finalize();   // after the program's own exit handlers
    return result;
  };
  proc.on('uncaughtException', (err) => {
    recordError(err, false);
    proc.exit(1);
  });

  const worker = new Worker(new URL(import.meta.url), {
    workerData: { code, shared, script: scriptName, maxEvents: payload.max_events >= 0 ? Math.floor(payload.max_events) : 1500,
      deadline: payload.deadline > 0 ? payload.deadline : 8, resultPath: payload.result_path },
  });
  worker.on('message', (message) => {
    if (message === 'ran') worker.unref();   // from here on the program's own work keeps Node alive
  });
  worker.on('error', (err) => {
    if (finalized) return;
    finalized = true;
    const text = stringify({ status: 'error', events: [], final: null, output_truncated: false, inp: 0,
      duration_ms: 0, error: { type: 'TracerError', message: toText(err && err.message || err), line: null, traceback: [] } });
    fs.writeFileSync(payload.result_path, text);
    proc.reallyExit(0);
  });
  // The debugger thread picks the recorder up through the inspector, then removes this property.
  defineProperty(realm, Symbol.for('codelens.tracer'), { value: recorder, configurable: true, enumerable: false });
}

// ===================================================================== debugger thread
function workerCrash(err) {
  try {
    const text = JSON.stringify({ status: 'error', events: [], final: null, output_truncated: false, inp: 0,
      duration_ms: 0, error: { type: 'TracerError', message: String(err && err.stack || err).slice(0, 600), line: null, traceback: [] } });
    fs.writeFileSync(workerData.resultPath + '.tmp', text);
    fs.renameSync(workerData.resultPath + '.tmp', workerData.resultPath);
  } finally {
    process.kill(process.pid, 'SIGKILL');
  }
}

async function driveDebugger() {
  const { code, shared, script, maxEvents, deadline, resultPath } = workerData;
  const S = new Int32Array(shared);
  const session = new inspector.Session();
  session.connectToMainThread();
  const post = (method, params) => new Promise((resolve, reject) => {
    session.post(method, params, (err, result) => (err ? reject(err) : resolve(result)));
  });

  const lineStarts = [0];
  for (let i = 0; i < code.length; i++) {
    const ch = code[i];
    if (ch === '\r') { if (code[i + 1] === '\n') i++; lineStarts.push(i + 1); }
    else if (ch === '\n' || ch === LS || ch === PS) lineStarts.push(i + 1);
  }
  const offsetOf = (loc) => (lineStarts[loc.lineNumber] ?? code.length) + (loc.columnNumber || 0);
  const lineText = (line) => code.slice(lineStarts[line - 1] ?? code.length, lineStarts[line] ?? code.length);

  const events = [];           // finished events, each one already JSON text
  let reserved = 0;            // events decided on, including those still waiting for their snapshot
  let pending = 0;             // snapshot requests not answered yet
  let finishing = null;        // status once the run is being wrapped up
  let done = null;             // the main thread's closing message
  let completed = false;
  let freeRun = false;         // too deep to trace step by step: let the program run on
  let started = performance.now();
  let lineEvents = 0;
  let callEvents = 0;
  let last = null;             // {fid, func, line, frames} of the newest event
  let compileError = null;
  let diagnostics = null;

  let scriptId = null;
  let holder = null;
  const SYNTHETIC = new Set(['<instance_members_initializer>', '<static_initializer>']);
  const mod = { fid: 0, name: '<module>', line: null, cols: new Set() };
  const stack = [];            // live function frames, outermost first
  const suspended = new Map(); // function key -> frames that left the stack without returning (await, yield)
  const entryLoc = new Map();  // function key -> where a fresh call first stops
  const paramCache = new Map();
  let nextFid = 1;
  let popNext = false;         // the top frame was at its return when we last paused
  let threw = false;           // an exception was thrown at the last pause

  function complete(status) {
    if (completed) return;
    completed = true;
    let error = done ? done.error : null;
    let final = null;
    if (compileError) error = compileError;
    if (done && status !== 'step_limit' && status !== 'timeout' && done.final) {
      final = '{"frames":[{"id":0,"func":"<module>","line":' + (mod.line ?? 1) + ',"locals":' + done.final + '}],"out":'
        + Atomics.load(S, OUT) + ',"inp":' + Atomics.load(S, INP) + '}';
    }
    if (status === 'error' && error && error.line == null && last) error.line = last.line;
    const text = '{"status":' + JSON.stringify(status) + ',"events":[' + events.join(',') + '],"final":' + (final || 'null')
      + ',"error":' + JSON.stringify(status === 'error' || status === 'compile_error' ? error : null)
      + (diagnostics ? ',"diagnostics":' + JSON.stringify(diagnostics) : '')
      + ',"output_truncated":' + (Atomics.load(S, TRUNC) ? 'true' : 'false')
      + ',"out":' + Atomics.load(S, OUT) + ',"inp":' + Atomics.load(S, INP)
      + ',"work":{"lines":' + lineEvents + ',"calls":' + callEvents + '}'
      + ',"duration_ms":' + (Math.round((performance.now() - started) * 10) / 10) + '}';
    try {
      fs.writeFileSync(resultPath + '.tmp', text);
      fs.renameSync(resultPath + '.tmp', resultPath);
    } finally {
      process.kill(process.pid, 'SIGKILL');   // also ends a main thread that is stuck in a loop
    }
  }
  // An error that ended the run without the debugger having stopped at its `throw` in the learner's
  // code (it was raised inside Node, or below the traced depth): close the trace with it.
  function closingException() {
    events.push('{"ev":"exception","line":' + last.line + ',"fid":' + last.fid + ',"func":' + JSON.stringify(last.func)
      + ',"frames":' + last.frames + ',"out":' + Atomics.load(S, OUT) + ',"inp":' + Atomics.load(S, INP)
      + ',"exc":' + JSON.stringify({ type: done.error.type, msg: String(done.error.message).slice(0, 300) }) + ',"first":true}');
  }
  function settle() {
    if (completed || pending > 0) return;
    if (finishing === 'step_limit') return complete('step_limit');
    if (!done) return;
    if (freeRun) {
      // The program went deeper than the tracer follows.  If it then ran out of stack, that is the
      // error to report; any other ending means the trace simply stops here.
      if (done.status === 'error' && done.error && done.error.type === 'RangeError' && last) {
        closingException();
        return complete('error');
      }
      return complete('step_limit');
    }
    if (done.status === 'error' && done.error && last && last.ev !== 'exception' && events.length < maxEvents
        && (done.error.line == null || done.error.line === last.line)) {
      closingException();
    }
    complete(done.status);
  }
  parentPort.on('message', (message) => {
    if (message && message.type === 'done') { done = message; settle(); }
  });

  const resume = () => session.post('Debugger.resume');
  const fkey = (cf) => (cf.functionLocation ? cf.functionLocation.lineNumber + ':' + cf.functionLocation.columnNumber : 'f:' + cf.functionName);

  function paramNames(cf) {
    const key = fkey(cf);
    if (paramCache.has(key)) return paramCache.get(key);
    const names = [];
    if (cf.functionLocation) {
      const text = code.slice(offsetOf(cf.functionLocation), offsetOf(cf.functionLocation) + 2000);
      let i = 0;
      const skipSpace = () => { while (i < text.length && /\s/.test(text[i])) i++; };
      skipSpace();
      if (text.startsWith('async', i) && !/[\w$]/.test(text[i + 5] || '')) { i += 5; skipSpace(); }
      if (text.startsWith('class', i)) { /* implicit constructor: no parameters of its own */ }
      else if (text[i] !== '(') {
        const m = /^[A-Za-z_$][\w$]*/.exec(text.slice(i, i + 200));
        if (m) names.push(m[0]);
      } else {
        const parts = [];
        let depth = 0;
        let begin = i + 1;
        let quote = null;
        for (; i < text.length; i++) {
          const ch = text[i];
          if (quote) { if (ch === '\\') i++; else if (ch === quote) quote = null; continue; }
          if (ch === '"' || ch === "'" || ch === '`') { quote = ch; continue; }
          if (ch === '(' || ch === '[' || ch === '{') depth++;
          else if (ch === ')' || ch === ']' || ch === '}') {
            depth--;
            if (depth === 0) { parts.push(text.slice(begin, i)); break; }
          } else if (ch === ',' && depth === 1) { parts.push(text.slice(begin, i)); begin = i + 1; }
        }
        for (let part of parts) {
          part = part.trim().replace(/^\.\.\./, '').trim();
          const m = /^[A-Za-z_$][\w$]*/.exec(part);
          if (m) names.push(m[0]);
          else for (const id of part.match(/[A-Za-z_$][\w$]*(?!\s*:)/g) || []) names.push(id);   // destructuring
        }
      }
    }
    paramCache.set(key, names);
    return names;
  }
  function isConstructor(cf) {
    if (!cf.functionLocation) return false;
    const at = offsetOf(cf.functionLocation);
    return code.startsWith('class', at) || /constructor\s*$/.test(code.slice(Math.max(0, at - 40), at));
  }
  const toArgument = (remote) => {
    if (!remote) return {};
    if (remote.objectId) return { objectId: remote.objectId };
    if ('unserializableValue' in remote) return { unserializableValue: remote.unserializableValue };
    if ('value' in remote) return { value: remote.value };
    return {};
  };

  function onPaused(params) {
    if (completed || finishing) return;   // the run is being wrapped up: leave the program stopped
    if (freeRun) return resume();
    const all = params.callFrames;
    const isException = params.reason === 'exception';
    const user = [];                      // frames of the learner's script, innermost first
    for (const cf of all) if (cf.location.scriptId === scriptId) user.push(cf);
    if (!user.length || params.reason === 'promiseRejection') return resume();
    if (all[0].location.scriptId !== scriptId) {
      // Stopped inside Node's own code (an error raised by a library function).  Whether the
      // learner's code catches it is not known yet; if it ends the run, settle() reports it.
      if (isException) threw = true;
      return resume();
    }

    // Class field initialisers run in a hidden function of their own; show them as lines of the
    // constructor (or of the code that defines the class).
    let override = null;
    const real = [];
    for (let i = 0; i < user.length; i++) {
      if (SYNTHETIC.has(user[i].functionName)) {
        if (i === 0) override = user[i];
        continue;
      }
      real.push(user[i]);
    }
    if (override && override.returnValue) return resume();
    real.reverse();                       // outermost first
    let topLevel = null;
    if (real.length && !real[0].scopeChain.some((scope) => scope.type === 'local')) topLevel = real.shift();
    const count = real.length;
    const at = (override || all[0]).location;
    const line = at.lineNumber + 1;
    const col = at.columnNumber || 0;
    const returned = override ? undefined : all[0].returnValue;
    const out = Atomics.load(S, OUT);
    const inp = Atomics.load(S, INP);

    // ---- which frames are still the ones we know?
    if (popNext) { stack.pop(); popNext = false; }
    let keep = 0;
    while (keep < stack.length && keep < count && stack[keep].key === fkey(real[keep])) keep++;
    for (let i = stack.length - 1; i >= keep; i--) {
      // Gone without returning: unwound by an exception, or parked at an await / yield.
      if (!threw) {
        if (!suspended.has(stack[i].key)) suspended.set(stack[i].key, []);
        suspended.get(stack[i].key).push(stack[i]);
      }
    }
    stack.length = keep;
    threw = false;

    const pauseEvents = [];
    const fresh = new Set();
    const emit = (ev, depth, evLine, state, extra) => {
      const lines = [mod.line ?? 1];
      for (let i = 0; i < depth; i++) lines.push(stack[i].line ?? stack[i].first);
      pauseEvents.push({ ev, line: evLine, fid: state.fid, func: state.name, depth, lines, out, inp, extra });
    };
    const callerLine = (i) => (i < 0 ? (topLevel ? topLevel.location.lineNumber + 1 : null) : real[i].location.lineNumber + 1);

    // ---- frames below the top one are waiting inside a call: keep their line current
    for (let i = -1; i < keep && i < count - 1; i++) {
      const state = i < 0 ? mod : stack[i];
      const now = callerLine(i);
      if (now === null || state.line === now) continue;
      state.line = now;
      state.cols = new Set();
      // A call written on a later line of a statement: the debugger did not stop there on its own.
      if (i === keep - 1 && keep < count) emit('line', i + 1, now, state);
    }

    // ---- frames that are new at this pause
    for (let j = keep; j < count; j++) {
      const cf = real[j];
      const isTop = j === count - 1;
      const key = fkey(cf);
      const here = isTop ? line + ':' + col : null;
      const known = entryLoc.get(key);
      let state = null;
      if (isTop && known !== undefined && known !== here) {
        const parked = suspended.get(key);
        if (parked && parked.length) state = parked.shift();   // an async function or generator going on
      }
      if (state) { stack.push(state); continue; }
      if (isTop && known === undefined) entryLoc.set(key, here);
      state = { fid: nextFid++, key, name: cf.functionName || '<anonymous>', first: cf.functionLocation ? cf.functionLocation.lineNumber + 1 : line,
        line: null, cols: new Set() };
      stack.push(state);
      fresh.add(state.fid);
      emit('call', stack.length, state.first, state);
      if (!isTop) {
        state.line = cf.location.lineNumber + 1;
        emit('line', stack.length, state.line, state);
      }
    }

    // ---- the frame the program is stopped in
    const top = count ? stack[stack.length - 1] : mod;
    const depth = stack.length;
    let wantReturn = false;
    let wantThrown = false;
    let carry = false;
    if (stack.length > MAX_USER_DEPTH) {
      freeRun = true;
    } else if (isException) {
      if (top.line !== line) { top.line = line; top.cols = new Set([col]); emit('line', depth, line, top); }
      emit('exception', depth, line, top, 'exc');
      wantThrown = true;
      threw = true;
    } else if (returned && count) {
      // V8 stops at the closing brace for a function that ends without `return`; like Python, that
      // is reported at the last line that ran.
      if (top.line === null || (line !== top.line && /\breturn\b/.test(lineText(line)))) { top.line = line; emit('line', depth, line, top); }
      emit('return', depth, top.line, top, 'ret');
      wantReturn = true;
      popNext = true;
      // At a return V8 hides the variables of enclosing blocks.  After a `return ...;` statement
      // (not the closing brace) they are what the previous stop in this frame saw, if it looked.
      carry = top.snapped === true && code[offsetOf(at)] !== '}';
    } else if (returned) {
      // the end of the top-level code: nothing to report
    } else if (top.line !== line) {
      top.line = line;
      top.cols = new Set([col]);
      emit('line', depth, line, top);
    } else if (top.cols.has(col)) {
      top.cols = new Set([col]);      // back at a place already visited on this line: a one-line loop
      emit('line', depth, line, top);
    } else {
      top.cols.add(col);              // further along the same line
    }

    // ---- limits
    let limit = false;
    if (reserved + pauseEvents.length > maxEvents) {
      pauseEvents.length = Math.max(0, maxEvents - reserved);
      limit = true;
    }
    reserved += pauseEvents.length;
    top.snapped = pauseEvents.length > 0;
    if (pauseEvents.length) {
      // ---- ask the main thread for the variables of the frames involved
      const frames = [{ id: 0, func: '"<module>"' }];
      for (const state of stack) frames.push({ id: state.fid, func: JSON.stringify(state.name) });
      const wanted = new Set([0, frames.length - 1]);
      if (frames.length <= FULL_STACK_DEPTH) for (let i = 0; i < frames.length; i++) wanted.add(i);
      for (const event of pauseEvents) wanted.add(event.depth);
      const spec = { fr: [], r: 0, x: 0 };
      const args = [null];
      const slots = [];
      for (let i = 0; i < frames.length; i++) {
        if (!wanted.has(i)) continue;
        const entry = { f: frames[i].id, s: 0 };
        if (i === 0) {
          entry.m = 1;
          if (topLevel) {
            for (const scope of topLevel.scopeChain) {
              if (scope.type === 'script' || scope.type === 'global') break;
              if (scope.type === 'with' || !scope.object.objectId) continue;
              args.push({ objectId: scope.object.objectId });
              entry.s++;
            }
          }
          const script = user[0].scopeChain.find((scope) => scope.type === 'script');
          if (script && script.object.objectId) { args.push({ objectId: script.object.objectId }); entry.s++; entry.g = 1; }
        } else {
          const cf = real[i - 1];
          for (const scope of cf.scopeChain) {
            if (scope.type === 'script' || scope.type === 'global' || scope.type === 'module' || scope.type === 'eval') break;
            if (scope.type === 'with' || !scope.object.objectId) continue;
            args.push({ objectId: scope.object.objectId });
            entry.s++;
          }
          const self = (override && i === frames.length - 1 ? override : cf).this;
          if (self && self.type === 'object' && self.objectId && self.className !== 'global') {
            args.push({ objectId: self.objectId });
            entry.t = 1;
          }
          if (fresh.has(frames[i].id)) entry.p = paramNames(cf);
          if (wantReturn && i === frames.length - 1) {
            entry.d = 1;
            if (carry) entry.c = 1;
          }
        }
        spec.fr.push(entry);
        slots.push(i);
      }
      const hasReturn = wantReturn && pauseEvents.some((event) => event.extra === 'ret');
      const hasThrown = wantThrown && pauseEvents.some((event) => event.extra === 'exc');
      if (hasReturn) {
        const cf = all[0];
        const built = returned.type === 'undefined' && cf.this && cf.this.type === 'object' && cf.this.objectId
          && cf.this.className !== 'global' && (isConstructor(cf) || cf.this.className === cf.functionName);
        args.push(toArgument(built ? cf.this : returned));   // `new` gives back the object, not undefined
        spec.r = 1;
      }
      if (hasThrown) { args.push(toArgument(params.data)); spec.x = 1; }
      args[0] = { value: JSON.stringify(spec) };
      pending++;
      session.post('Runtime.callFunctionOn', {
        objectId: holder, functionDeclaration: 'function(){return this.apply(this.snap,this,arguments)}',
        arguments: args, returnByValue: true, silent: true,
      }, (err, reply) => {
        pending--;
        const values = !err && reply && reply.result && Array.isArray(reply.result.value) ? reply.result.value : [];
        const locals = new Array(frames.length).fill(null);
        slots.forEach((index, k) => { locals[index] = typeof values[k] === 'string' ? values[k] : '{}'; });
        let k = slots.length;
        const ret = hasReturn ? values[k++] : null;
        const exc = hasThrown && typeof values[k] === 'string' ? JSON.parse(values[k]) : null;
        for (const event of pauseEvents) {
          if (event.extra === 'exc' && exc && !exc.first) { reserved--; continue; }   // the same error thrown again
          let stackText = '';
          for (let i = 0; i <= event.depth; i++) {
            stackText += (i ? ',' : '') + '{"id":' + frames[i].id + ',"func":' + frames[i].func + ',"line":' + event.lines[i]
              + (locals[i] !== null ? ',"locals":' + locals[i] : '') + '}';
          }
          let text = '{"ev":"' + event.ev + '","line":' + event.line + ',"fid":' + event.fid + ',"func":' + JSON.stringify(event.func)
            + ',"frames":[' + stackText + '],"out":' + event.out + ',"inp":' + event.inp;
          if (event.extra === 'ret' && typeof ret === 'string') text += ',"ret":' + ret;
          if (event.extra === 'exc') {
            text += ',"exc":' + JSON.stringify(exc ? { type: exc.type, msg: exc.msg } : { type: 'Error', msg: '' }) + ',"first":true';
          }
          events.push(text + '}');
          if (event.ev === 'line') lineEvents++;
          else if (event.ev === 'call') callEvents++;
          last = { ev: event.ev, fid: event.fid, func: event.func, line: event.line, frames: '[' + stackText + ']' };
        }
        settle();
      });
    }
    if (limit) { finishing = 'step_limit'; settle(); return; }
    if (freeRun) {
      // Switching the debugger off also lets the program go on.  (Breakpoints that are merely
      // deactivated still cost V8 a stack walk each, which takes seconds on a deep stack.)
      session.post('Debugger.disable', () => {});
      return;
    }
    resume();
  }
  session.on('Debugger.paused', ({ params }) => {
    try { onPaused(params); } catch (err) { workerCrash(err); }
  });

  // ---- set everything up, then run the program
  await post('Runtime.enable');
  await post('Debugger.enable');
  const grabbed = await post('Runtime.evaluate', {
    expression: "(() => { const key = Symbol.for('codelens.tracer'); const r = globalThis[key]; delete globalThis[key]; return r; })()",
  });
  holder = grabbed.result.objectId;
  // Without its register optimiser V8 keeps a break location at the start of `return x;`.  The
  // tracer needs that stop: at the return itself V8 no longer shows block-scoped variables.  (Set
  // only now, for the learner's script: Node starts slower when its own code is compiled this way.)
  try { createRequire(import.meta.url)('node:v8').setFlagsFromString('--no-ignition-reo'); } catch { /* fewer stops */ }
  const compiled = await post('Runtime.compileScript', { expression: code, sourceURL: script || DEFAULT_SCRIPT, persistScript: true });
  if (compiled.exceptionDetails) {
    const details = compiled.exceptionDetails;
    const described = details.exception && details.exception.description ? details.exception.description.split('\n')[0] : details.text;
    const m = /^(\w+): ([\s\S]*)$/.exec(described || '');
    const line = details.lineNumber + 1;
    compileError = { type: m ? m[1] : 'SyntaxError', message: m ? m[2] : String(described), line, offset: details.columnNumber + 1,
      text: lineText(line).split(LINE_BREAK)[0], traceback: [] };
    diagnostics = [{ line, column: details.columnNumber + 1, severity: 'error', message: compileError.message }];
    return complete('compile_error');
  }
  scriptId = compiled.scriptId;
  const possible = await post('Debugger.getPossibleBreakpoints', {
    start: { scriptId, lineNumber: 0, columnNumber: 0 }, restrictToFunction: false,
  });
  await Promise.all(possible.locations.map((loc) => post('Debugger.setBreakpoint', {
    location: { scriptId, lineNumber: loc.lineNumber, columnNumber: loc.columnNumber },
  }).catch(() => null)));
  await post('Debugger.setPauseOnExceptions', { state: 'all' });

  started = performance.now();
  setTimeout(() => complete('timeout'), deadline * 1000);
  const ran = await post('Runtime.runScript', { scriptId });
  if (completed) return;
  if (ran.exceptionDetails && ran.exceptionDetails.exception) {
    session.post('Runtime.callFunctionOn', {
      objectId: holder, functionDeclaration: 'function(e){this.fail(e)}',
      arguments: [toArgument(ran.exceptionDetails.exception)], silent: true,
    });
    return;
  }
  parentPort.postMessage('ran');
}
