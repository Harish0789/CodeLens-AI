"""CodeLens AI - C / C++ step tracer.  This file runs *inside gdb* (gdb's own Python).

    gdb -q -batch -x c_gdb.py program.exe        with CODELENS_C_TRACE=<config.json>

It must stay standalone: gdb's Python and the standard library only.  c_trace.py
compiles the learner's program with debug information, writes the config and
starts gdb; this script then single-steps the program and records, for every
line of the *learner's own files*, the same events the Python tracer records
(see tracer_runtime.py): ``line``, ``call``, ``return`` and ``exception``, each
with a snapshot of the call stack and its variables.

config: {"sources": [absolute paths of the learner's files], "language": "c" | "cpp",
         "stdin": path, "stdout": path, "result": path, "max_events": int,
         "deadline": float (seconds), "interactive": bool, "pattern": bool}

What a learner sees is shaped here:

* structs and objects reached through pointers are followed, so a linked list or
  a tree arrives as linked objects, exactly like Python objects do;
* a local variable appears once the line that declares it has run; memory that
  was never given a value is shown as ``?`` (the program is compiled so that
  such memory holds a known filler pattern instead of leftovers);
* blocks from malloc / calloc / new[] are shown as arrays of their real length;
* library code is stepped over - only the learner's lines become steps.
"""
import bisect
import itertools
import json
import os
import re
import struct
import sys
import threading
import time

import gdb

CFG = json.load(open(os.environ["CODELENS_C_TRACE"], encoding="utf-8"))
CPP = CFG["language"] == "cpp"
MAX_EVENTS = int(CFG["max_events"])
DEADLINE = float(CFG["deadline"])
INTERACTIVE = bool(CFG["interactive"])
WINDOWS = os.name == "nt"

MAX_ITEMS = 60        # container elements serialised per value
MAX_DEPTH = 4         # nesting depth of plain containers
MAX_CHAIN = 40        # how far linked objects are followed
MAX_NODES = 160       # objects and containers serialised for one variable
MAX_REPR = 160
MAX_TEXT = 200        # characters read of a C string
FULL_STACK_DEPTH = 6  # frames whose locals are all captured at every event
MAX_USER_DEPTH = 150  # deepest call stack a learner program may reach
FILLER = 0xFE         # -ftrivial-auto-var-init=pattern and the wrapped malloc fill memory with this byte

SIGNALS = {
    "SIGSEGV": ("SegmentationFault", "the program read or wrote memory that does not belong to it"),
    "SIGBUS": ("SegmentationFault", "the program read or wrote memory that does not belong to it"),
    "SIGFPE": ("DivisionByZero", "integer division or remainder by zero"),
    "SIGABRT": ("Aborted", "the program stopped itself with abort()"),
    "SIGILL": ("IllegalInstruction", "the processor met an instruction it cannot run"),
}
MESSAGE_FIRST = {"runtime_error", "logic_error", "invalid_argument", "out_of_range", "domain_error",
                 "length_error", "range_error", "overflow_error", "underflow_error"}   # the text sits right after the vtable
SEQUENCES = {"vector", "deque", "list", "forward_list", "array", "stack", "queue", "priority_queue",
             "initializer_list", "span", "valarray"}
SETS = {"set", "multiset", "unordered_set", "unordered_multiset"}
MAPS = {"map", "multimap", "unordered_map", "unordered_multimap"}


def norm(path):
    return os.path.normcase(os.path.abspath(path)).replace("\\", "/")


USER = {norm(p) for p in CFG["sources"]}
SOURCE = {}
for _path in CFG["sources"]:
    try:
        with open(_path, encoding="utf-8", errors="replace") as _fh:
            SOURCE[norm(_path)] = _fh.read().split("\n")
    except OSError:
        SOURCE[norm(_path)] = []
try:
    with open(CFG["stdin"], "rb") as _fh:
        STDIN = _fh.read()
except OSError:
    STDIN = b""
STDIN_LINES = STDIN.count(b"\n") + (0 if STDIN.endswith(b"\n") or not STDIN else 1)
STDIN_TEXT = STDIN.replace(b"\r\n", b"\n")     # what the program sees once Windows' line ends are translated


def short(text, limit=MAX_REPR):
    return text if len(text) <= limit else text[: limit - 1] + "…"


def quote(text):
    out = []
    for ch in text:
        if ch == '"' or ch == "\\":
            out.append("\\" + ch)
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\t":
            out.append("\\t")
        elif ch < " " or ch == "\x7f":
            out.append("\\x%02x" % ord(ch))
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


_file_cache = {}
_made_cache = {}


def compiler_made(frame, path):
    """A constructor, destructor or operator= the learner did not write (C++ makes them when needed)."""
    function = frame.function()
    if function is None:
        return False
    key = (function.name, function.line)
    hit = _made_cache.get(key)
    if hit is None:
        name = function.name or ""
        own = re.sub(r"<[^<>]*>", "", name.split("(")[0]).split("::")[-1].lstrip("~")
        written = re.search(r"(?<![\w~])~?\s*%s\s*\(" % re.escape(own), text_at(path, function.line)) if own else True
        hit = _made_cache[key] = "lambda" not in name and not written
    return hit


def source_of(frame):
    """(path of the learner's file this frame is in, or None; the frame's position)."""
    try:
        sal = frame.find_sal()
    except gdb.error:
        return None, None
    symtab = sal.symtab
    if symtab is None:
        return None, sal
    name = symtab.filename
    hit = _file_cache.get(name)
    if hit is None:
        try:
            full = norm(symtab.fullname())
        except Exception:
            full = ""
        hit = _file_cache[name] = full if full in USER else ""
    if hit and CPP and compiler_made(frame, hit):
        return None, sal
    return (hit or None), sal


def text_at(path, line):
    lines = SOURCE.get(path) or []
    return lines[line - 1] if 0 < line <= len(lines) else ""


# ------------------------------------------------------------------ values
def brief(a):
    """Text of a member: an object held by another object is written as Node(...)."""
    if a.get("t") == "object" and "attrs" in a:
        return "%s(…)" % a["cls"]
    items = a.get("items")
    if items and a.get("t") in ("list", "tuple") and any(x.get("t") == "object" for x in items):
        inner = ", ".join(brief(x) for x in items[:6]) + (", …" if len(items) > 6 else "")
        return ("[%s]" if a["t"] == "list" else "(%s)") % inner
    return a["r"]


def type_name(t):
    name = t.name or t.tag or str(t)
    for lead in ("struct ", "class ", "union ", "const "):
        if name.startswith(lead):
            name = name[len(lead):]
    return name


def is_char(t):
    return t.sizeof == 1 and t.code in (gdb.TYPE_CODE_INT, gdb.TYPE_CODE_CHAR) and (t.name or "") in ("char", "char8_t")


class Serializer:
    """Turns gdb values into the small JSON descriptions the rest of CodeLens works with."""

    def __init__(self):
        self.ids = {}
        self.budget = MAX_NODES
        self.blocks = None      # heap blocks known to the runtime, for this stop: ([starts], [sizes])
        self.block_sym = None

    def new_stop(self):
        self.blocks = None

    def oid(self, addr, kind):
        key = (addr, kind) if addr is not None else ("temp", len(self.ids))
        if key not in self.ids:
            self.ids[key] = len(self.ids) + 1
        return self.ids[key]

    def ser(self, value):
        self.budget = MAX_NODES
        try:
            return self._ser(value, 0, ())
        except gdb.MemoryError:
            return {"t": "unknown", "r": "<unreadable memory>"}
        except Exception as exc:   # a value must never break the trace
            return {"t": "unknown", "r": "<unreadable: %s>" % type(exc).__name__}

    def safe(self, value, depth, seen):
        try:
            return self._ser(value, depth, seen)
        except gdb.MemoryError:
            return {"t": "unknown", "r": "<unreadable memory>"}
        except gdb.error:
            return {"t": "unknown", "r": "<unreadable>"}

    # -- scalars
    def _ser(self, v, depth, seen):
        t = v.type.strip_typedefs()
        code = t.code
        if code in (gdb.TYPE_CODE_REF, gdb.TYPE_CODE_RVALUE_REF):
            return self._ser(v.referenced_value(), depth, seen)
        if code == gdb.TYPE_CODE_PTR:
            return self._pointer(v, t, depth, seen)
        if code == gdb.TYPE_CODE_ARRAY:
            return self._array(v, t, depth, seen)
        if code in (gdb.TYPE_CODE_STRUCT, gdb.TYPE_CODE_UNION):
            return self._struct(v, t, depth, seen)
        if code == gdb.TYPE_CODE_BOOL:
            n = int(v)
            return {"t": "bool", "r": "?" if n == FILLER else "true" if n else "false"}
        if is_char(t):
            n = int(v) & 0xFF
            if n == FILLER:
                return {"t": "char", "r": "?"}
            escapes = {0: "\\0", 9: "\\t", 10: "\\n", 13: "\\r", 39: "\\'", 92: "\\\\"}
            body = escapes.get(n) or (chr(n) if 32 <= n < 127 else "\\x%02x" % n)
            return {"t": "char", "r": "'%s'" % body}
        if code in (gdb.TYPE_CODE_INT, gdb.TYPE_CODE_CHAR):
            n = int(v)
            size = t.sizeof
            if size in (2, 4, 8) and (n & ((1 << (8 * size)) - 1)) == int.from_bytes(bytes([FILLER]) * size, "little"):
                return {"t": "int", "r": "?"}
            return {"t": "int", "r": str(n)}
        if code == gdb.TYPE_CODE_ENUM:
            return {"t": "enum", "r": short(str(v))}
        if code == gdb.TYPE_CODE_FLT:
            x = float(v)
            if t.sizeof == 4:
                if struct.pack("<f", x) == bytes([FILLER]) * 4:
                    return {"t": "float", "r": "?"}
                return {"t": "float", "r": repr(float("%.7g" % x))}
            if t.sizeof == 8 and struct.pack("<d", x) == bytes([FILLER]) * 8:
                return {"t": "float", "r": "?"}
            return {"t": "float", "r": repr(x)}
        if code == gdb.TYPE_CODE_FUNC:
            return {"t": "function", "r": short(str(v))}
        return {"t": short(str(t), 40), "r": short(str(v))}

    # -- heap blocks (malloc / calloc / realloc / new are wrapped by the runtime, which keeps a table)
    def load_blocks(self):
        starts, sizes = [], []
        try:
            if self.block_sym is None:
                self.block_sym = (int(gdb.parse_and_eval("(unsigned long long) &codelens_blocks")),
                                  int(gdb.parse_and_eval("(unsigned long long) &codelens_nblocks")))
            table, counter = self.block_sym
            inferior = gdb.selected_inferior()
            count = struct.unpack("<i", bytes(inferior.read_memory(counter, 4)))[0]
            count = max(0, min(count, 4096))
            if count:
                words = struct.unpack("<%dQ" % (2 * count), bytes(inferior.read_memory(table, 16 * count)))
                pairs = sorted(zip(words[0::2], words[1::2]))
                starts = [p for p, _ in pairs]
                sizes = [n for _, n in pairs]
        except Exception:
            pass
        self.blocks = (starts, sizes)

    def block_items(self, addr, size):
        """How many values of ``size`` bytes the heap block starting at ``addr`` holds (None: not such a block)."""
        if size <= 0:
            return None
        if self.blocks is None:
            self.load_blocks()
        starts, sizes = self.blocks
        k = bisect.bisect_right(starts, addr) - 1
        if k < 0:
            return None
        start, length = starts[k], sizes[k]
        if not (start <= addr <= start + 16 and addr < start + length):   # new T[n] keeps a count in front
            return None
        return (start + length - addr) // size

    # -- pointers
    def _pointer(self, v, t, depth, seen):
        addr = int(v)
        if addr == 0:
            return {"t": "NoneType", "r": "nullptr" if CPP else "NULL"}
        if addr == int.from_bytes(bytes([FILLER]) * t.sizeof, "little"):
            return {"t": "pointer", "r": "?"}
        target = t.target().strip_typedefs()
        code = target.code
        if code == gdb.TYPE_CODE_FUNC:
            found = re.search(r"<([^>+]+)", str(v))
            return {"t": "function", "r": found.group(1) if found else hex(addr)}
        if code == gdb.TYPE_CODE_VOID:
            return {"t": "pointer", "r": hex(addr)}
        if is_char(target):
            return self._text(addr, MAX_TEXT, None)
        count = self.block_items(addr, target.sizeof)
        if count is not None and count > 1:
            return self._items(lambda i: (v + i).dereference(), count, addr, "block", depth, seen)
        try:
            pointee = v.dereference()
            pointee.fetch_lazy()
        except (gdb.MemoryError, gdb.error):
            return {"t": "pointer", "r": "%s (not valid memory)" % hex(addr)}
        if code in (gdb.TYPE_CODE_STRUCT, gdb.TYPE_CODE_UNION):
            return self.safe(pointee, depth, seen)
        inner = self.safe(pointee, depth + 1, seen)
        return {"t": "pointer", "r": "→ " + inner["r"]}

    def _text(self, addr, limit, exact):
        """A C string at ``addr``; ``exact`` is the size of the array holding it, when that is known."""
        inferior = gdb.selected_inferior()
        raw = b""
        want = min(limit, exact) if exact else limit
        for size in (want, 32, 8, 1):
            if size > want:
                continue
            try:
                raw = bytes(inferior.read_memory(addr, size))
                break
            except (gdb.MemoryError, gdb.error):
                continue
        else:
            return {"t": "str", "r": "<unreadable text>"}
        if raw and all(b == FILLER for b in raw[: min(len(raw), 8)]):
            return {"t": "str", "r": "?"}
        end = raw.find(b"\0")
        cut = end == -1 and not (exact and exact <= len(raw))
        body = raw if end == -1 else raw[:end]
        text = body.decode("utf-8", "replace")
        return {"t": "str", "r": short(quote(text) + ("…" if cut else "")), "len": len(text)}

    # -- arrays
    def _array(self, v, t, depth, seen):
        try:
            low, high = t.range()
            count = high - low + 1
        except Exception:
            low, count = 0, 0
        element = t.target().strip_typedefs()
        addr = int(v.address) if v.address is not None else None
        if count < 0:
            count = 0
        if is_char(element) and addr is not None:
            return self._text(addr, MAX_TEXT, max(count, 1))
        return self._items(lambda i: v[low + i], count, addr, "array:%s" % element, depth, seen)

    def _items(self, get, count, addr, kind, depth, seen, tname="list", brackets="[]"):
        oid = self.oid(addr, kind)
        if depth >= MAX_DEPTH or oid in seen or self.budget <= 0:
            stub = {"t": tname, "id": oid, "len": count, "ref": True, "r": "[...]"}
            if oid not in seen:
                stub["cut"] = True
            return stub
        self.budget -= 1
        seen = seen + (oid,)
        items = [self.safe(get(i), depth + 1, seen) for i in range(min(count, MAX_ITEMS))]
        body = ", ".join(brief(x) for x in items) + (", …" if count > len(items) else "")
        return {"t": tname, "id": oid, "len": count, "items": items,
                "r": short(brackets[0] + body + brackets[1])}

    # -- structs, classes and the standard library's containers
    def _struct(self, v, t, depth, seen):
        name = type_name(t)
        if name in ("_iobuf", "FILE", "_IO_FILE"):
            return {"t": "file", "r": "<open file>"}
        if name.startswith("std::") or name.startswith("__gnu_cxx::"):
            made = self._std(v, name, depth, seen)
            if made is not None:
                return made
        addr = int(v.address) if v.address is not None else None
        oid = self.oid(addr, name)
        if len(seen) >= MAX_CHAIN or oid in seen or self.budget <= 0:
            stub = {"t": "object", "cls": name, "id": oid, "ref": True, "r": "<%s>" % name}
            if oid not in seen:
                stub["cut"] = True
            return stub
        self.budget -= 1
        attrs = {}
        self._fields(v, t, attrs, seen + (oid,))
        body = ", ".join("%s=%s" % (k, brief(a)) for k, a in attrs.items())
        return {"t": "object", "cls": name, "id": oid, "attrs": attrs, "r": short("%s(%s)" % (name, body))}

    def _fields(self, v, t, attrs, seen):
        for field in t.fields():
            if len(attrs) >= MAX_ITEMS:
                return
            if field.is_base_class:
                self._fields(v[field], field.type.strip_typedefs(), attrs, seen)
            elif not hasattr(field, "bitpos") or field.artificial:
                continue     # a static member, or something the compiler added (the vtable pointer)
            elif not field.name:
                self._fields(v[field], field.type.strip_typedefs(), attrs, seen)   # anonymous struct / union
            elif field.name.startswith("_vptr"):
                continue
            else:
                attrs[field.name] = self.safe(v[field], 0, seen)   # container nesting is counted per object

    def _std(self, v, name, depth, seen):
        found = re.match(r"(?:std|__gnu_cxx)::(?:__cxx11::|__debug::|__1::)?(\w+)", name)
        base = found.group(1) if found else ""
        if base in ("basic_string", "basic_string_view"):
            return self._std_string(v, base)
        if base == "array":
            try:
                return self._ser(v["_M_elems"], depth, seen)
            except gdb.error:
                return None
        if base == "pair":
            try:
                items = [self.safe(v["first"], depth + 1, seen), self.safe(v["second"], depth + 1, seen)]
            except gdb.error:
                return None
            return {"t": "tuple", "id": self.oid(int(v.address) if v.address is not None else None, name),
                    "len": 2, "items": items, "r": short("(%s, %s)" % (brief(items[0]), brief(items[1])))}
        try:
            printer = gdb.default_visualizer(v)
        except Exception:
            printer = None
        if printer is None:
            return None
        try:
            summary = str(printer.to_string()) if hasattr(printer, "to_string") else ""
        except Exception:
            return {"t": base or "object", "r": "?"}
        if base in ("unique_ptr", "shared_ptr", "weak_ptr"):
            pointer = getattr(printer, "pointer", None)
            if not isinstance(pointer, gdb.Value):
                found = re.search(r"0x[0-9a-fA-F]+", summary)
                if "nullptr" in summary or (found and int(found.group(0), 16) == 0):
                    return {"t": "NoneType", "r": "nullptr"}
                return {"t": base, "r": short(summary)}
            return self._pointer(pointer, pointer.type.strip_typedefs(), depth, seen)
        if base not in SEQUENCES and base not in SETS and base not in MAPS and base not in ("pair", "tuple"):
            return {"t": base or "object", "r": short(summary)}
        size = re.search(r"(?:of length|with) (\d+)", summary)
        count = int(size.group(1)) if size else None
        if count is not None and count > 5_000_000:
            return {"t": "list", "r": "?"}      # not constructed yet: its memory still holds the filler
        addr = int(v.address) if v.address is not None else None
        oid = self.oid(addr, name)
        tname = "dict" if base in MAPS else "set" if base in SETS else "tuple" if base in ("pair", "tuple") else "list"
        if depth >= MAX_DEPTH or oid in seen or self.budget <= 0:
            stub = {"t": tname, "id": oid, "len": count or 0, "ref": True, "r": "{...}" if tname == "dict" else "[...]"}
            if oid not in seen:
                stub["cut"] = True
            return stub
        self.budget -= 1
        seen = seen + (oid,)
        try:
            wanted = MAX_ITEMS * (2 if base in MAPS else 1)
            children = [child for _, child in itertools.islice(printer.children(), wanted)]
        except Exception:
            return {"t": tname, "r": "?"}
        if base in MAPS:
            pairs = list(zip(children[0::2], children[1::2]))
            entries = [[self.safe(k, depth + 1, seen), self.safe(val, depth + 1, seen)] for k, val in pairs]
            total = count if count is not None else len(entries)
            body = ", ".join("%s: %s" % (k["r"], brief(val)) for k, val in entries) + (", …" if total > len(entries) else "")
            return {"t": "dict", "id": oid, "len": total, "entries": entries, "r": short("{" + body + "}")}
        items = [self.safe(child, depth + 1, seen) for child in children]
        total = count if count is not None and base not in ("pair", "tuple") else len(items)
        body = ", ".join(brief(x) for x in items) + (", …" if total > len(items) else "")
        text = ("{%s}" if tname == "set" else "(%s)" if tname == "tuple" else "[%s]") % body
        return {"t": tname, "id": oid, "len": total, "items": items, "r": short(text)}

    def _std_string(self, v, base):
        try:
            if base == "basic_string":
                pointer, length = v["_M_dataplus"]["_M_p"], int(v["_M_string_length"])
            else:
                pointer, length = v["_M_str"], int(v["_M_len"])
            if length < 0 or length > 5_000_000:
                return {"t": "str", "r": "?"}
            if length == 0:
                return {"t": "str", "r": '""', "len": 0}
            text = pointer.string("utf-8", "replace", min(length, MAX_TEXT))
            return {"t": "str", "r": short(quote(text) + ("…" if length > MAX_TEXT else "")), "len": length}
        except (gdb.MemoryError, gdb.error):
            return {"t": "str", "r": "?"}


# ------------------------------------------------------------------- tracing
class Finish(gdb.FinishBreakpoint):
    """Stops where a function hands control back, so that its return value can be read."""

    def stop(self):
        return True

    def out_of_scope(self):
        pass


class Tracer:
    def __init__(self):
        self.events = []
        self.stack = []          # one record per frame of the learner's code, outermost (main) first
        self.next_id = 1
        self.status = None
        self.error = None
        self.final = None
        self.lock = threading.Lock()
        self.written = False
        self.started = time.perf_counter()
        self.last = {}           # why the program stopped last
        self.exited = False
        self.exit_code = None
        self.command = None      # the gdb command that led to the current stop
        self.touched = 0         # lines of the input the program has started reading
        self.echoes = []         # where typed lines appear in the output: {"at": bytes of output, "line": n}
        self.unwinding = False   # an exception is travelling up: frames disappear without returning
        self.pending = None      # the exception that was thrown and not yet caught
        self.catch_throw = self.catch_catch = None
        self.ser = Serializer()
        self.globals = None
        self.skipped = set()
        self.main_snap = None
        self.idle = 0            # stops in a row that produced no event

    # -- reading the stopped program
    def out_size(self):
        try:
            return os.path.getsize(CFG["stdout"])
        except OSError:
            return 0

    def user_frames(self):
        frames = []
        frame = gdb.newest_frame()
        walked = 0
        while frame is not None and walked < 3000:
            path, sal = source_of(frame)
            if path is not None and frame.type() in (gdb.NORMAL_FRAME, gdb.INLINE_FRAME):
                frames.append((frame, frame.name() or "?", path, sal))
            try:
                frame = frame.older()
            except gdb.error:
                break
            walked += 1
        frames.reverse()
        return frames

    def global_values(self, frames):
        if self.globals is None:
            self.globals = []
            seen = set()
            # A system library can also have a main.c. Use the stopped
            # learner's actual compilation unit instead of resolving a basename.
            units = {path: sal.symtab for _, _, path, sal in frames if path in USER}
            for symtab in units.values():
                try:
                    blocks = (symtab.global_block(), symtab.static_block())
                except Exception:
                    continue
                for block in blocks:
                    for sym in block:
                        try:
                            # ELF globals may be unresolved until GDB reads their value.
                            variable = sym.is_variable or sym.addr_class == getattr(gdb, "SYMBOL_LOC_UNRESOLVED", -1)
                            mine = variable and sym.symtab is not None and norm(sym.symtab.fullname()) in USER
                        except Exception:
                            mine = False
                        if mine and sym.name and sym.name not in seen and not sym.name.startswith("__"):
                            seen.add(sym.name)
                            self.globals.append(sym)
            self.globals.sort(key=lambda s: s.line)
        values = {}
        for sym in self.globals:
            try:
                values[sym.name] = self.ser.ser(sym.value(frames[0][0]))
            except Exception:
                continue
        return values

    def locals_of(self, frame, rec):
        try:
            block = frame.block()
        except RuntimeError:
            return {}
        found, names = [], set()
        reached = rec["reached"]
        while block is not None and not block.is_global and not block.is_static:
            for sym in block:
                if not (sym.is_variable or sym.is_argument) or sym.name in names:
                    continue
                if sym.name.startswith("__") and sym.name != "__func__":
                    continue          # helpers the compiler made (a range-for's hidden iterators)
                if sym.name == "__func__":
                    continue
                if not sym.is_argument and sym.line > reached:
                    continue          # declared further down: it does not exist yet
                names.add(sym.name)
                found.append(sym)
            if block.function is not None:
                break
            block = block.superblock
        found.sort(key=lambda s: (not s.is_argument, s.line))
        values = {}
        for sym in found:
            try:
                values[sym.name] = self.ser.ser(sym.value(frame))
            except Exception:
                continue
        return values

    def snapshot(self, frames):
        """The call stack as the Python tracer reports it: the globals first, then one entry per frame."""
        self.ser.new_stop()
        count = min(len(frames), len(self.stack))
        bottom_line = frames[0][3].line if frames else 0
        out = [{"id": 0, "func": "<module>", "line": bottom_line, "locals": self.global_values(frames)}]
        full = count + 1 <= FULL_STACK_DEPTH
        for idx in range(count):
            frame, name, _path, sal = frames[idx]
            rec = self.stack[idx]
            entry = {"id": rec["id"], "func": name, "line": sal.line}
            if full or idx == count - 1 or idx == 0:
                entry["locals"] = self.locals_of(frame, rec)
            out.append(entry)
        if count and "locals" in out[1]:
            self.main_snap = out[:2]
        return out

    def emit(self, event, out):
        event["out"] = out
        event["inp"] = self.touched
        with self.lock:
            self.events.append(event)
        self.idle = 0

    # -- input: which lines has the program started to read, and has it run out?
    def read_input(self, out):
        try:
            probe = int(gdb.parse_and_eval("((long long (*)(void)) codelens_probe)()"))
        except Exception:
            return True
        at_end = probe & 1
        if probe & 2:
            # cin with its own buffer: bytes taken from the file, minus what still waits in the buffer
            taken, unread = (probe >> 2) >> 20, (probe >> 2) & 0xFFFFF
            seen = STDIN[:taken]
            head = STDIN_TEXT[: max(0, len(seen) - seen.count(b"\r\n") - unread)]
        else:
            head = STDIN[: probe >> 2]
        if head:
            touched = min(head.count(b"\n") + (0 if head.endswith(b"\n") else 1), STDIN_LINES)
            while self.touched < touched:
                self.echoes.append({"at": out, "line": self.touched, "n": len(self.events)})
                self.touched += 1
        if at_end and INTERACTIVE:
            while self.touched < STDIN_LINES:      # whatever was typed has been taken
                self.echoes.append({"at": out, "line": self.touched, "n": len(self.events)})
                self.touched += 1
            self.status = "needs_input"
            return False
        return True

    # -- what each stop means
    def at_stop(self):
        """Look at where the program stopped, record what happened, and say how to go on (None: stop tracing)."""
        last, self.last = self.last, {}
        signal = last.get("signal")
        if signal and signal not in ("SIGTRAP", "SIGINT"):
            return self.crashed(signal)
        numbers = last.get("bps") or ()
        if self.catch_throw is not None and self.catch_throw in numbers:
            self.thrown()
            return "continue"
        if self.catch_catch is not None and self.catch_catch in numbers:
            self.caught()
            return "finish"
        try:
            top = gdb.newest_frame()
        except gdb.error:
            return None
        path, sal = source_of(top)
        if path is None:
            # inside library code: let it finish and come back to the learner's line
            self.idle += 1
            if self.idle > 4000:
                self.status = "step_limit"
                return None
            self.skip_folder(sal)
            try:
                outer = top.older()
            except gdb.error:
                outer = None
            if outer is None:
                return "continue"
            return "finish" if self.user_frames() else "continue"

        frames = self.user_frames()
        if not frames:
            return "continue"
        out = self.out_size()
        if not self.read_input(out):
            return None
        keep = 0
        while keep < len(self.stack) and keep < len(frames) and self.stack[keep]["func"] == frames[keep][1]:
            keep += 1
        for rec in reversed(self.stack[keep:]):
            self.popped(rec, out)
        del self.stack[keep:]
        self.unwinding = False
        pushed = False
        for index in range(keep, len(frames)):
            self.pushed(frames, index, out)
            pushed = True
        if len(self.stack) > MAX_USER_DEPTH:
            return self.too_deep(frames, out)
        rec = self.stack[-1]
        line = sal.line
        by_step = self.command == "step" and not last.get("bps")
        if not (pushed or line != rec["cur"] or by_step):
            self.idle += 1
            if self.idle > 4000:
                self.status = "step_limit"
                return None
            return "step"            # back in the middle of a line (a call on it has just returned)
        if rec["cur"] is not None:
            rec["reached"] = max(rec["reached"], rec["cur"])   # the line we were on has now run
        rec["cur"] = line
        snap = self.snapshot(frames)
        rec["snap"] = snap
        closing = line == rec["end"] and rec["last"] is not None and text_at(path, line).strip().startswith("}")
        if closing:
            return "step"            # the function's closing brace: its return is reported with its last line
        self.emit({"ev": "line", "line": line, "fid": rec["id"], "func": rec["func"], "frames": snap}, out)
        rec["last"] = line
        if len(self.events) >= MAX_EVENTS:
            self.status = "step_limit"
            return None
        return "step"

    def pushed(self, frames, index, out):
        frame, name, path, sal = frames[index]
        function = frame.function()
        end = sal.line
        try:
            block = frame.block()
            while block is not None and block.function is None:
                block = block.superblock
            if block is not None:
                end = gdb.find_pc_line(block.end - 1).line
        except Exception:
            pass
        rec = {"id": self.next_id, "func": name, "cur": None, "last": None, "snap": None, "fin": None,
               "reached": 0, "decl": function.line if function is not None else sal.line, "end": end}
        self.next_id += 1
        self.stack.append(rec)
        if rec["id"] == 1:
            return                   # main itself: the program starts here, nothing called it
        try:
            rec["fin"] = Finish(frame, internal=True)
        except Exception:
            rec["fin"] = None
        snap = self.snapshot(frames[: index + 1])
        rec["snap"] = snap
        self.emit({"ev": "call", "line": rec["decl"], "fid": rec["id"], "func": name, "frames": snap}, out)

    def popped(self, rec, out):
        fin = rec.get("fin")
        value = None
        if fin is not None:
            try:
                returned = fin.return_value
                if returned is not None:
                    value = self.ser.ser(returned)
            except Exception:
                value = None
            try:
                if fin.is_valid():
                    fin.delete()
            except Exception:
                pass
        if self.unwinding or rec["id"] == 1 or rec["snap"] is None:
            return                   # left through an exception, or main ending: no return to show
        self.emit({"ev": "return", "line": rec["last"] or rec["decl"], "fid": rec["id"], "func": rec["func"],
                   "frames": rec["snap"], "ret": value}, out)

    def skip_folder(self, sal):
        """Tell gdb not to step into this library folder again (it is stepped over from now on)."""
        symtab = sal.symtab if sal is not None else None
        if symtab is None or len(self.skipped) > 60:
            return
        try:
            folder = os.path.dirname(symtab.fullname()).replace("\\", "/")
        except Exception:
            return
        key = folder if WINDOWS else symtab.fullname()
        if not folder or key in self.skipped or " " in folder or any(norm(folder) == os.path.dirname(u) for u in USER):
            return
        self.skipped.add(key)
        try:
            if WINDOWS:
                gdb.execute("skip -gfi %s/*" % folder, to_string=True)
            else:
                # Use just this compilation unit on Unix. Relative debug paths
                # in system libraries can resolve under the program directory.
                filename = key
                if re.fullmatch(r"[\w./+\-]+", filename):
                    gdb.execute("skip -file " + filename, to_string=True)
                else:
                    return
        except gdb.error:
            pass

    # -- things going wrong
    def where(self, frames):
        if not frames:
            return None, []
        trail = [{"line": sal.line, "func": name, "code": text_at(path, sal.line).strip()}
                 for _frame, name, path, sal in frames]
        return trail[-1]["line"], trail[-12:]

    def fail(self, kind, message, frames, out, emit=True):
        line, trail = self.where(frames)
        if emit and frames and self.stack:
            count = min(len(frames), len(self.stack))
            rec = self.stack[count - 1]
            snap = self.snapshot(frames[:count])
            self.emit({"ev": "exception", "line": frames[count - 1][3].line, "fid": rec["id"], "func": rec["func"],
                       "frames": snap, "first": True, "exc": {"type": kind, "msg": short(message, 300)}}, out)
        self.status = "error"
        self.error = {"type": kind, "message": short(message, 400), "line": line, "traceback": trail,
                      "frames_total": len(frames)}
        return None

    def uncaught(self):
        """The C++ runtime's last words when an exception reaches the top: (type, message) or None."""
        try:
            with open(CFG["stdout"], "rb") as fh:
                fh.seek(max(0, self.out_size() - 1500))
                tail = fh.read().decode("utf-8", "replace")
        except OSError:
            return None
        found = re.search(r"terminate called after throwing an instance of '([^']+)'(?:\s+what\(\):\s*(.*))?", tail)
        if not found:
            return None
        return found.group(1).split("::")[-1], (found.group(2) or "").strip()

    def crashed(self, signal):
        frames = self.user_frames()
        thrown = self.uncaught()
        if thrown is not None or self.pending is not None:
            kind = thrown[0] if thrown else self.pending["type"]
            message = (thrown[1] if thrown else "") or (self.pending or {}).get("message") or ""
            text = "uncaught exception: " + message if message else "an exception was thrown and nothing caught it"
            already = self.pending is not None       # the throw itself has been recorded as a step
            self.pending = None
            return self.fail(kind, text, frames, self.out_size(), emit=not already)
        kind, meaning = SIGNALS.get(signal, ("Crash", "the operating system stopped the program"))
        return self.fail(kind, "%s (%s)" % (meaning, signal), frames, self.out_size())

    def too_deep(self, frames, out):
        return self.fail("StackOverflow", "the call stack is %d calls deep and still growing: a function keeps "
                         "calling itself without reaching its stopping case" % MAX_USER_DEPTH, frames, out)

    def thrown(self):
        """A `throw` statement was reached (gdb stops inside the C++ runtime's __cxa_throw)."""
        kind, message = "exception", ""
        try:
            # Linux libstdc++ can place its throw catchpoint at a SystemTap
            # probe after the entry argument registers have been reused.
            try:
                thing = int(gdb.parse_and_eval("$_probe_arg0"))
                info = int(gdb.parse_and_eval("$_probe_arg1"))
            except (gdb.error, ValueError, TypeError):
                thing = int(gdb.parse_and_eval("$rcx" if WINDOWS else "$rdi"))
                info = int(gdb.parse_and_eval("$rdx" if WINDOWS else "$rsi"))
            mangled = gdb.parse_and_eval("(char*)(*(void**)(%d + 8))" % info).string()
            text = gdb.execute("demangle _ZTS" + mangled, to_string=True).strip()
            kind = text.replace("typeinfo name for ", "") or kind
            plain = kind.split("::")[-1]
            if kind.startswith("std::") and plain in MESSAGE_FIRST:
                message = gdb.parse_and_eval("*(char**)(%d + 8)" % thing).string("utf-8", "replace")[:300]
            elif kind in ("char const*", "const char*", "char*"):
                message = gdb.parse_and_eval("*(char**)%d" % thing).string("utf-8", "replace")[:300]
                kind = "text"
            elif kind in ("int", "long", "unsigned int", "short"):
                message = str(int(gdb.parse_and_eval("*(int*)%d" % thing)))
            elif not kind.startswith("std::"):
                gdb.execute("set language c++", to_string=True)
                try:
                    what = gdb.parse_and_eval("((%s*)%d)->what()" % (kind, thing))
                    message = what.string("utf-8", "replace")[:300]
                finally:
                    gdb.execute("set language auto", to_string=True)
        except Exception:
            pass
        kind = kind.split("::")[-1] if kind.startswith("std::") else kind
        frames = self.user_frames()
        self.pending = {"type": kind, "message": message}
        if frames and self.stack:
            count = min(len(frames), len(self.stack))
            rec = self.stack[count - 1]
            self.pending["line"], self.pending["traceback"] = self.where(frames)
            self.emit({"ev": "exception", "line": frames[count - 1][3].line, "fid": rec["id"], "func": rec["func"],
                       "frames": self.snapshot(frames[:count]), "first": True,
                       "exc": {"type": kind, "msg": short(message, 300)}}, self.out_size())
        self.unwinding = True

    def caught(self):
        """A catch block is about to run: the frames between the throw and here are gone."""
        if self.pending is None and self.events and not self.unwinding:
            # thrown inside the library (vector::at, stoi ...): the last line we saw is where it came from
            before = self.events[-1]
            if before["ev"] == "line":
                self.emit({"ev": "exception", "line": before["line"], "fid": before["fid"], "func": before["func"],
                           "frames": before["frames"], "first": True,
                           "exc": {"type": "exception", "msg": "thrown by a library function called on this line"}},
                          self.out_size())
        self.pending = None
        self.unwinding = True

    # -- the result
    def conclude(self):
        if self.status is None:
            self.status = "ok"
            code = self.exit_code or 0
            uncaught = self.uncaught()
            if self.pending is not None or uncaught:
                kind = (self.pending or {}).get("type") or "exception"
                message = (self.pending or {}).get("message") or ""
                if uncaught:
                    kind = uncaught[0]
                    message = uncaught[1] or message
                line = (self.pending or {}).get("line")
                trail = (self.pending or {}).get("traceback") or []
                if self.pending is None and self.events:
                    before = self.events[-1]
                    line = before["line"]
                    trail = [{"line": line, "func": before["func"], "code": ""}]
                    if before["ev"] == "line":
                        self.emit({"ev": "exception", "line": line, "fid": before["fid"], "func": before["func"],
                                   "frames": before["frames"], "first": True,
                                   "exc": {"type": kind, "msg": short(message, 300)}}, self.out_size())
                self.status = "error"
                self.error = {"type": kind, "message": short("uncaught exception: " + message if message else
                                                             "an exception was thrown and nothing caught it", 400),
                              "line": line, "traceback": trail, "frames_total": len(trail)}
            elif code not in (0,) and code >= 0xC0000000:
                # the program died without gdb being told why (Windows status code)
                names = {0xC0000005: ("SegmentationFault", "the program read or wrote memory that does not belong to it"),
                         0xC0000094: ("DivisionByZero", "integer division or remainder by zero"),
                         0xC00000FD: ("StackOverflow", "the call stack grew until it ran out of space")}
                kind, meaning = names.get(code, ("Crash", "the operating system stopped the program"))
                before = self.events[-1] if self.events else None
                self.status = "error"
                self.error = {"type": kind, "message": "%s (exit code 0x%X)" % (meaning, code),
                              "line": before["line"] if before else None, "traceback": [], "frames_total": 0}
        self.finish(self.status)

    def finish(self, status):
        with self.lock:
            if self.written:
                return
            self.written = True
            events = list(self.events)
            final = None
            if status == "ok" and self.main_snap is not None:
                final = {"frames": self.main_snap}
            elif events:
                final = {"frames": events[-1]["frames"]}
            result = {"status": status, "events": events, "final": final, "error": self.error,
                      "touched": self.touched, "echoes": self.echoes, "exit_code": self.exit_code,
                      "out_size": self.out_size(), "stdin_lines": STDIN_LINES,
                      "duration_ms": round((time.perf_counter() - self.started) * 1000, 1)}
            tmp = CFG["result"] + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(result, fh, ensure_ascii=False)
            os.replace(tmp, CFG["result"])


TRACER = Tracer()


def on_stop(event):
    TRACER.last = {"signal": getattr(event, "stop_signal", None),
                   "bps": tuple(b.number for b in (getattr(event, "breakpoints", None) or ()))}


def on_exit(event):
    TRACER.exited = True
    TRACER.exit_code = getattr(event, "exit_code", None)


def watchdog():
    time.sleep(DEADLINE)
    TRACER.finish("timeout")
    try:
        pid = gdb.selected_inferior().pid
        if pid:
            os.kill(pid, 9)
    except Exception:
        pass
    os._exit(0)


def catchpoint(what):
    try:
        text = gdb.execute("catch " + what, to_string=True)
        found = re.search(r"Catchpoint (\d+)", text)
        return int(found.group(1)) if found else None
    except gdb.error:
        return None


def watch_user_calls():
    """Stop at user functions even if GDB steps over calls on a mixed library line."""
    for path in USER:
        try:
            symtab = gdb.decode_line("%s:1" % os.path.basename(path))[1][0].symtab
            for block in (symtab.static_block(), symtab.global_block()):
                for symbol in block:
                    if not symbol.is_function or not symbol.symtab or not symbol.line:
                        continue
                    if norm(symbol.symtab.fullname()) != path or symbol.name == "main":
                        continue
                    try:
                        gdb.Breakpoint(source=symtab.filename, function=symbol.name, internal=True)
                    except gdb.error:
                        continue
        except (gdb.error, AttributeError, IndexError, TypeError):
            continue


def main():
    for setting in ("pagination off", "confirm off", "width 0", "print thread-events off",
                    "print inferior-events off", "breakpoint pending on", "style enabled off",
                    "print elements 200", "print repeats 0", "max-value-size 262144", "print object off",
                    "print static-members off"):
        try:
            gdb.execute("set " + setting, to_string=True)
        except gdb.error:
            pass
    if CPP:
        # vector, map, string ... are read through the printers that ship with the compiler
        for folder in CFG.get("printers") or []:
            if folder not in sys.path:
                sys.path.insert(0, folder)
        try:
            from libstdcxx.v6.printers import register_libstdcxx_printers
            register_libstdcxx_printers(None)
        except Exception:
            pass
    gdb.events.stop.connect(on_stop)
    gdb.events.exited.connect(on_exit)
    gdb.execute("tbreak main", to_string=True)
    if not WINDOWS:
        watch_user_calls()
    if CPP:
        TRACER.catch_throw = catchpoint("throw")
        TRACER.catch_catch = catchpoint("catch")
    threading.Thread(target=watchdog, daemon=True).start()
    try:
        gdb.execute("run < %s > %s 2>&1" % (CFG["stdin_arg"], CFG["stdout_arg"]), to_string=True)
    except gdb.error as exc:
        TRACER.status = "crash"
        TRACER.error = {"type": "RuntimeCrash", "message": short(str(exc), 300), "line": None, "traceback": []}
    while TRACER.status is None and not TRACER.exited:
        command = TRACER.at_stop()
        if command is None:
            break
        TRACER.command = command
        try:
            gdb.execute(command, to_string=True)
        except gdb.error as exc:
            if TRACER.exited:
                break
            if command == "finish":      # nothing to finish in the outermost frame
                try:
                    TRACER.command = "continue"
                    gdb.execute("continue", to_string=True)
                    continue
                except gdb.error:
                    pass
            if not TRACER.exited and gdb.selected_inferior().pid:
                TRACER.status = "crash"
                TRACER.error = {"type": "RuntimeCrash", "message": short(str(exc), 300), "line": None, "traceback": []}
            break
    TRACER.conclude()
    try:
        if gdb.selected_inferior().pid:
            gdb.execute("kill", to_string=True)
    except gdb.error:
        pass


try:
    main()
except Exception as exc:      # never leave the caller without a result
    TRACER.error = TRACER.error or {"type": "TracerError", "message": "%s: %s" % (type(exc).__name__, exc),
                                    "line": None, "traceback": []}
    TRACER.finish(TRACER.status or "crash")
