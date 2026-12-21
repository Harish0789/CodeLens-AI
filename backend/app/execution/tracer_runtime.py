"""CodeLens AI - execution tracer runtime.

This file runs in a *separate, isolated* Python process (see sandbox.py).  It
must stay standalone: only the standard library, no imports from the app.

    python -P -X utf8 tracer_runtime.py <payload.json> <result.json>

payload: {"code": str, "stdin": str, "trace": bool, "max_events": int,
          "deadline": float (seconds), "max_output": int,
          "interactive": bool, "seed": int | None, "strict": bool, "filename": str}

By default the program runs the way it would from a terminal: it may import
any module installed on this computer, open files, and import the other files
of its project, which the parent process has placed in the working directory.
With ``strict`` only the modules in SAFE_MODULES can be imported and open(),
eval() and exec() are withheld (the original classroom sandbox).

With ``interactive`` set, a call to input() that finds no more input lines
does not fail: the run stops with status ``needs_input`` so the interface can
ask the learner, exactly where a terminal would wait, and then run again with
the answer added.  ``seed`` fixes the random module so those repeated runs of
one session see the same "random" numbers.

The learner's program is compiled under the pseudo file name ``<codelens>``
and executed with ``sys.settrace`` installed, so that every line, call, return
and exception in *user* code is recorded together with a snapshot of the
variables at that moment.
"""
import builtins
import collections
import io
import json
import os
import sys
import threading
import time
import types

USER_FILE = "<codelens>"

# Strict mode only: the modules a learner program may import; anything else raises ImportError.
SAFE_MODULES = {
    "math", "cmath", "random", "itertools", "functools", "collections", "heapq",
    "bisect", "string", "re", "datetime", "time", "typing", "dataclasses", "enum",
    "abc", "copy", "json", "statistics", "decimal", "fractions", "operator",
    "array", "queue", "textwrap", "pprint", "numbers", "calendar", "__future__",
}
BLOCKED_BUILTINS = ("open", "exec", "eval", "compile", "breakpoint", "help", "input",
                    "__import__", "exit", "quit")

MAX_ITEMS = 60        # container elements serialised per value
MAX_DEPTH = 4         # nesting depth of plain containers (a list in a list in a list ...)
MAX_CHAIN = 40        # how far linked objects are followed: nodes of a list, levels of a tree
MAX_NODES = 160       # objects and containers serialised for one variable
MAX_REPR = 160        # characters of repr kept per value
FULL_STACK_DEPTH = 6  # frames whose locals are all captured at every event
MAX_USER_DEPTH = 150  # deepest call stack a learner program may reach


def _short(text, limit=MAX_REPR):
    return text if len(text) <= limit else text[: limit - 1] + "…"


class Serializer:
    """Turns live Python values into small JSON-friendly descriptions."""

    def __init__(self):
        self._ids = {}
        self._keep = []  # keeps objects alive so id() values are never reused
        self._budget = MAX_NODES

    def oid(self, obj):
        key = id(obj)
        if key not in self._ids:
            self._ids[key] = len(self._ids) + 1
            self._keep.append(obj)
        return self._ids[key]

    def ser(self, v, depth=0, seen=()):
        if not seen:
            self._budget = MAX_NODES  # a fresh variable gets a fresh budget
        try:
            return self._ser(v, depth, seen)
        except Exception as exc:  # a value must never break the trace
            return {"t": type(v).__name__, "r": "<unreadable: %s>" % type(exc).__name__}

    def _ser(self, v, depth, seen):
        t = type(v)
        if v is None:
            return {"t": "NoneType", "r": "None"}
        if t is bool:
            return {"t": "bool", "r": repr(v)}
        if t is int:
            r = repr(v) if abs(v) < 10 ** 40 else "%.6e" % v
            return {"t": "int", "r": r}
        if t in (float, complex):
            return {"t": t.__name__, "r": repr(v)}
        if t is str:
            return {"t": "str", "r": _short(repr(v)), "len": len(v)}
        if t is bytes:
            return {"t": "bytes", "r": _short(repr(v)), "len": len(v)}
        if isinstance(v, dict):
            return self._container(v, depth, seen, is_dict=True)
        if isinstance(v, (list, tuple, set, frozenset, collections.deque)):
            return self._container(v, depth, seen, is_dict=False)
        if isinstance(v, (types.FunctionType, types.BuiltinFunctionType, types.MethodType)):
            return {"t": "function", "r": getattr(v, "__name__", "function") + self._signature(v)}
        if isinstance(v, type):
            return {"t": "class", "r": v.__name__}
        if isinstance(v, types.ModuleType):
            return {"t": "module", "r": v.__name__}
        if isinstance(v, range):
            return {"t": "range", "r": repr(v)}
        if t.__module__ == "__main__" or getattr(t, "__codelens_user__", False):
            return self._object(v, depth, seen)
        try:
            text = repr(v)
        except Exception:
            text = "<%s>" % t.__name__
        return {"t": t.__name__, "r": _short(text)}

    @staticmethod
    def _signature(fn):
        code = getattr(fn, "__code__", None)
        if code is None:
            return "()"
        return "(" + ", ".join(code.co_varnames[: code.co_argcount]) + ")"

    def _container(self, v, depth, seen, is_dict):
        tname = type(v).__name__
        oid = self.oid(v)
        size = len(v)
        if depth >= MAX_DEPTH or oid in seen or self._budget <= 0:
            stub = {"t": tname, "id": oid, "len": size, "ref": True,
                    "r": "{...}" if is_dict else "[...]"}
            if oid not in seen:
                stub["cut"] = True  # left out because of a size limit, not because it repeats
            return stub
        self._budget -= 1
        seen = seen + (oid,)
        out = {"t": tname, "id": oid, "len": size}
        if is_dict:
            entries = []
            for k in list(v.keys())[:MAX_ITEMS]:
                entries.append([self.ser(k, depth + 1, seen), self.ser(v[k], depth + 1, seen)])
            out["entries"] = entries
            body = ", ".join("%s: %s" % (k["r"], val["r"]) for k, val in entries)
            if size > len(entries):
                body += ", …"
            text = "{" + body + "}"
            if tname not in ("dict",):
                text = "%s(%s)" % (tname, text)
        else:
            items = list(v)
            if isinstance(v, (set, frozenset)):
                try:
                    items.sort()
                except TypeError:
                    items.sort(key=repr)
            ser_items = [self.ser(x, depth + 1, seen) for x in items[:MAX_ITEMS]]
            out["items"] = ser_items
            body = ", ".join(x["r"] for x in ser_items)
            if size > len(ser_items):
                body += ", …"
            if isinstance(v, list):
                text = "[" + body + "]"
            elif isinstance(v, tuple):
                text = "(" + body + ("," if size == 1 else "") + ")"
            elif isinstance(v, (set, frozenset)):
                text = ("{" + body + "}") if size else "set()"
            else:
                text = "%s([%s])" % (tname, body)
            if tname not in ("list", "tuple", "set") and not text.startswith(tname):
                text = "%s(%s)" % (tname, text)
        out["r"] = _short(text)
        return out

    @classmethod
    def _brief(cls, a):
        """Text of an attribute: an object held by another object is written as Node(…)."""
        if a.get("t") == "object" and "attrs" in a:
            return "%s(…)" % a["cls"]
        items = a.get("items")
        if items and a.get("t") in ("list", "tuple") and any(x.get("t") == "object" for x in items):
            inner = ", ".join(cls._brief(x) for x in items[:6]) + (", …" if len(items) > 6 else "")
            return ("[%s]" if a["t"] == "list" else "(%s)") % inner
        return a["r"]

    def _object(self, v, depth, seen):
        cls = type(v).__name__
        oid = self.oid(v)
        # Objects that point at each other (list nodes, tree nodes) are followed far deeper than
        # nested containers, so a whole linked list or tree is captured, not its first four nodes.
        if len(seen) >= MAX_CHAIN or oid in seen or self._budget <= 0:
            stub = {"t": "object", "cls": cls, "id": oid, "ref": True, "r": "<%s>" % cls}
            if oid not in seen:
                stub["cut"] = True
            return stub
        self._budget -= 1
        seen = seen + (oid,)
        try:
            raw = dict(vars(v))
        except TypeError:
            raw = {}
        attrs = {}
        for name in list(raw)[:MAX_ITEMS]:
            if not name.startswith("__"):
                attrs[name] = self.ser(raw[name], 0, seen)  # container nesting is counted per object
        body = ", ".join("%s=%s" % (k, self._brief(a)) for k, a in attrs.items())
        return {"t": "object", "cls": cls, "id": oid, "attrs": attrs,
                "r": _short("%s(%s)" % (cls, body))}


class Output(io.TextIOBase):
    """Captures everything the program prints."""

    def __init__(self, limit):
        self.parts = []
        self.size = 0
        self.limit = limit
        self.truncated = False

    def writable(self):
        return True

    def write(self, text):
        if not isinstance(text, str):
            raise TypeError("write() argument must be str, not %s" % type(text).__name__)
        if self.size >= self.limit:
            self.truncated = True
            return len(text)
        room = self.limit - self.size
        if len(text) > room:
            text = text[:room]
            self.truncated = True
        self.parts.append(text)
        self.size += len(text)
        return len(text)

    def flush(self):
        pass

    def getvalue(self):
        return "".join(self.parts)


class _SysView(types.ModuleType):
    """The `sys` a learner program sees: its own stdout/argv/exit, everything else as in the real module."""

    def __getattr__(self, name):
        return getattr(sys, name)


class Runner:
    def __init__(self, payload, result_path):
        self.code = payload["code"]
        self.stdin_lines = payload.get("stdin", "").splitlines()
        self.trace = payload.get("trace", True)
        self.max_events = int(payload.get("max_events", 1500))
        self.deadline = float(payload.get("deadline", 6.0))
        self.result_path = result_path
        self.out = Output(int(payload.get("max_output", 60000)))
        self.ser = Serializer()
        self.events = []
        self.inputs_used = []
        self.input_index = 0
        self.input_spans = []  # [start, end) offsets of typed input inside the output
        self.interactive = bool(payload.get("interactive"))
        self.seed = payload.get("seed")
        self.waiting = None
        self.frame_ids = {}
        self.next_fid = 1
        self.exc_pending = set()
        self.last_exc = None
        self.class_defs = set()
        self.started = time.perf_counter()
        self.written = False
        self.lock = threading.Lock()
        self.module_frame = None
        self.source_lines = self.code.splitlines()
        self.strict = bool(payload.get("strict"))
        self.filename = payload.get("filename") or "main.py"
        self.lines_run = 0   # "count" mode: how much work the program did, without recording it
        self.calls_made = 0

    # ------------------------------------------------------------ sandbox
    def safe_import(self, name, globals=None, locals=None, fromlist=(), level=0):
        root = name.split(".")[0]
        if root == "sys" and level == 0:
            return self.fake_sys
        if not self.strict or (level == 0 and root in SAFE_MODULES):
            return __import__(name, globals, locals, fromlist, level)
        raise ImportError("module '%s' is not available in the CodeLens sandbox (strict mode)" % name)

    def fake_input(self, prompt=""):
        self.out.write(str(prompt))
        if self.input_index >= len(self.stdin_lines):
            if self.interactive:
                # Stop here and hand over to the learner; the run is repeated with their answer.
                self.waiting = {"prompt": str(prompt)}
                self.finish("needs_input", final=self.final_state())
                os._exit(0)
            raise EOFError("the program asked for input, but no more input lines were provided")
        line = self.stdin_lines[self.input_index]
        self.input_index += 1
        self.inputs_used.append(line)
        start = self.out.size
        self.out.write(line + "\n")  # echo, like typing in a terminal
        self.input_spans.append([start, start + len(line)])
        return line

    def build_globals(self):
        withheld = BLOCKED_BUILTINS if self.strict else ("breakpoint", "help", "input", "__import__", "exit", "quit")
        safe = {k: v for k, v in vars(builtins).items() if k not in withheld}
        safe["__import__"] = self.safe_import
        safe["input"] = self.fake_input
        if not self.strict:  # these two wait for a person at a keyboard; here they just say so
            safe["breakpoint"] = lambda *a, **k: None
            safe["help"] = lambda *a, **k: print("help() is interactive and is not available here.")

        def _exit(code=None):
            raise SystemExit(code)

        safe["exit"] = safe["quit"] = _exit
        fake_sys = _SysView("sys") if not self.strict else types.ModuleType("sys")
        fake_sys.argv = [self.filename]
        fake_sys.maxsize = sys.maxsize
        fake_sys.version = sys.version
        fake_sys.version_info = sys.version_info
        fake_sys.stdout = self.out
        fake_sys.stderr = self.out
        fake_sys.stdin = io.StringIO("\n".join(self.stdin_lines))
        fake_sys.exit = _exit
        fake_sys.getsizeof = sys.getsizeof
        fake_sys.getrecursionlimit = lambda: MAX_USER_DEPTH
        fake_sys.setrecursionlimit = lambda n: None
        self.fake_sys = fake_sys
        return {"__name__": "__main__", "__builtins__": safe,
                "__file__": os.path.join(os.getcwd(), self.filename)}

    # ------------------------------------------------------------ tracing
    def traced_code(self, code):
        if code.co_filename != USER_FILE:
            return False
        name = code.co_name
        if name == "<module>":
            return True
        if name.startswith("<"):
            return False  # lambdas, generator expressions, comprehensions
        return (name, code.co_firstlineno) not in self.class_defs

    def fid(self, frame):
        return self.frame_ids.get(id(frame), 0)

    def locals_of(self, frame):
        # Module level: read the globals dict.  f_locals of a module frame hides
        # globals while an inlined comprehension runs (PEP 709).
        source = frame.f_globals if frame.f_code.co_name == "<module>" else frame.f_locals
        result = {}
        for name, value in list(source.items()):
            if name.startswith("__") and name.endswith("__"):
                continue
            result[name] = self.ser.ser(value)
        return result

    def snapshot(self, frame):
        stack = []
        f = frame
        while f is not None:
            if self.traced_code(f.f_code):
                stack.append(f)
            f = f.f_back
        stack.reverse()
        full = len(stack) <= FULL_STACK_DEPTH
        frames = []
        last = len(stack) - 1
        for idx, fr in enumerate(stack):
            name = fr.f_code.co_name
            entry = {"id": self.fid(fr), "func": name, "line": fr.f_lineno}
            if full or idx == 0 or idx == last:
                entry["locals"] = self.locals_of(fr)
            frames.append(entry)
        return frames

    def record(self, ev, frame, **extra):
        if len(self.events) >= self.max_events:
            self.finish("step_limit")
            os._exit(0)
        event = {"ev": ev, "line": frame.f_lineno, "fid": self.fid(frame),
                 "func": frame.f_code.co_name, "frames": self.snapshot(frame),
                 "out": self.out.size, "inp": self.input_index}
        event.update(extra)
        self.events.append(event)

    def tracer(self, frame, event, arg):
        code = frame.f_code
        if code.co_filename != USER_FILE:
            return None
        if event == "call":
            if not self.traced_code(code):
                return None
            if code.co_name == "<module>":
                self.frame_ids[id(frame)] = 0
                self.module_frame = frame
                return self.tracer
            self.frame_ids[id(frame)] = self.next_fid
            self.next_fid += 1
            self.record("call", frame)
            if len(self.events[-1]["frames"]) > MAX_USER_DEPTH:
                # Raising here ends tracing, so the exception step is recorded first.
                message = "maximum recursion depth exceeded"
                caller = frame.f_back if frame.f_back and self.traced_code(frame.f_back.f_code) else frame
                self.record("exception", caller, first=True,
                            exc={"type": "RecursionError", "msg": message})
                raise RecursionError(message)
            return self.tracer
        key = id(frame)
        is_module = code.co_name == "<module>"
        if event == "line":
            self.exc_pending.discard(key)
            self.record("line", frame)
        elif event == "return":
            if key in self.exc_pending:
                self.exc_pending.discard(key)
                if not is_module:
                    self.record("unwind", frame)
            elif not is_module:
                self.record("return", frame, ret=self.ser.ser(arg))
            if not is_module:
                self.frame_ids.pop(key, None)
        elif event == "exception":
            exc_type, exc_value, _tb = arg
            if exc_type in (StopIteration, GeneratorExit):
                return self.tracer
            first = exc_value is not self.last_exc
            self.last_exc = exc_value
            self.exc_pending.add(key)
            self.record("exception", frame, first=first,
                        exc={"type": exc_type.__name__, "msg": _short(str(exc_value), 300)})
        return self.tracer

    def counter(self, frame, event, arg):
        """A light tracer that only counts executed lines and calls of the learner's code."""
        if frame.f_code.co_filename != USER_FILE:
            return None
        if event == "line":
            self.lines_run += 1
        elif event == "call" and frame.f_code.co_name != "<module>":
            self.calls_made += 1
        return self.counter

    # ------------------------------------------------------------ results
    def describe_error(self, exc):
        frames = []
        tb = exc.__traceback__
        while tb is not None:
            code = tb.tb_frame.f_code
            if code.co_filename == USER_FILE:
                line = tb.tb_lineno
                text = self.source_lines[line - 1].strip() if 0 < line <= len(self.source_lines) else ""
                frames.append({"line": line, "func": code.co_name, "code": text})
            tb = tb.tb_next
        info = {"type": type(exc).__name__, "message": _short(str(exc), 400),
                "traceback": frames[-12:], "frames_total": len(frames),
                "line": frames[-1]["line"] if frames else None}
        if isinstance(exc, RecursionError) and len(frames) >= 2:
            info["line"] = frames[-2]["line"]  # the call that went one level too deep
        if isinstance(exc, SyntaxError):
            info.update(line=exc.lineno, offset=exc.offset, text=(exc.text or "").rstrip("\n"),
                        message=exc.msg, end_line=getattr(exc, "end_lineno", None))
        return info

    def final_state(self):
        try:
            if self.module_frame is not None:
                return {"frames": [{"id": 0, "func": "<module>",
                                    "line": self.module_frame.f_lineno,
                                    "locals": self.locals_of(self.module_frame)}],
                        "out": self.out.size, "inp": self.input_index}
        except Exception:
            pass
        return None

    def finish(self, status, error=None, final=None):
        with self.lock:
            if self.written:
                return
            self.written = True
            result = {
                "status": status,
                "events": self.events,
                "final": final,
                "stdout": self.out.getvalue(),
                "output_truncated": self.out.truncated,
                "error": error,
                "inputs_used": self.inputs_used,
                "inputs_given": len(self.stdin_lines),
                "input_spans": self.input_spans,
                "waiting": self.waiting,
                "work": {"lines": self.lines_run, "calls": self.calls_made},
                "images": self.figures(),
                "duration_ms": round((time.perf_counter() - self.started) * 1000, 1),
            }
            tmp = self.result_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(result, fh, ensure_ascii=False)
            os.replace(tmp, self.result_path)

    def figures(self):
        """Charts the program drew with matplotlib, as PNG data URIs (they cannot pop up in a window here)."""
        pyplot = sys.modules.get("matplotlib.pyplot")
        if pyplot is None or self.strict:
            return []
        images = []
        try:
            import base64
            for number in pyplot.get_fignums()[:4]:
                buffer = io.BytesIO()
                pyplot.figure(number).savefig(buffer, format="png", dpi=80, bbox_inches="tight")
                images.append("data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii"))
        except Exception:
            pass
        return images

    def watchdog(self):
        self.finish("timeout")
        os._exit(0)

    def run(self):
        import ast

        try:
            tree = ast.parse(self.code, USER_FILE)
            code_obj = compile(tree, USER_FILE, "exec")
        except SyntaxError as exc:
            self.finish("syntax_error", error=self.describe_error(exc))
            return
        except (ValueError, RecursionError, MemoryError) as exc:
            self.finish("syntax_error", error={"type": type(exc).__name__, "message": str(exc),
                                               "line": None, "traceback": []})
            return
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                first = min([node.lineno] + [d.lineno for d in node.decorator_list])
                self.class_defs.add((node.name, first))

        namespace = self.build_globals()
        timer = threading.Timer(self.deadline, self.watchdog)
        timer.daemon = True
        timer.start()

        real_stdout, real_stderr = sys.stdout, sys.stderr
        sys.stdout = sys.stderr = self.out
        sys.setrecursionlimit(MAX_USER_DEPTH + (200 if self.trace else 20))
        status, error = "ok", None
        if self.seed is not None:
            import random
            random.seed(self.seed)
        if not self.strict:
            import warnings
            warnings.filterwarnings("ignore", message=".*non-interactive.*")  # plt.show() with no window
        try:
            if self.trace:
                sys.settrace(self.counter if self.trace == "count" else self.tracer)
            try:
                exec(code_obj, namespace)
            finally:
                sys.settrace(None)
        except SystemExit:
            status = "ok"
        except BaseException as exc:  # noqa: BLE001 - user code may raise anything
            status = "error"
            sys.setrecursionlimit(3000)
            error = self.describe_error(exc)
        finally:
            sys.setrecursionlimit(3000)
            sys.stdout, sys.stderr = real_stdout, real_stderr
        final = self.final_state() if self.trace and self.trace != "count" else None
        timer.cancel()
        self.finish(status, error=error, final=final)


def main():
    payload_path, result_path = sys.argv[1], sys.argv[2]
    with open(payload_path, encoding="utf-8") as fh:
        payload = json.load(fh)
    here = os.path.dirname(os.path.abspath(__file__))
    # the tracer's own folder must never be importable from a learner program (it holds a `trace.py`);
    # the project folder comes first, as it does when a script is run from a terminal
    sys.path[:] = [p for p in sys.path if os.path.abspath(p or os.getcwd()) != here]
    if not payload.get("strict"):
        sys.path.insert(0, os.getcwd())
    Runner(payload, result_path).run()


if __name__ == "__main__":
    main()
