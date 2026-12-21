"""Step-by-step tracing of C and C++ programs.

The program is compiled with debug information and then single-stepped by gdb,
which runs ``c_gdb.py`` in its own Python.  The result has the same raw shape
as the Python tracer's (see tracer_runtime.py), so the rest of CodeLens - the
steps, the visualizer, the study sheet - works on it unchanged.

Three things are added to the learner's program at link time (``RUNTIME_C`` /
``RUNTIME_CPP`` below); none of them changes what the program computes:

* output is not buffered, so each line's printing can be attributed to it;
* ``malloc`` / ``calloc`` / ``realloc`` / ``new`` keep a table of live blocks,
  so a pointer to a heap array can be drawn with its real length;
* a probe reports how far standard input has been read.

Needs ``gcc`` / ``g++`` and a ``gdb`` built with Python on the PATH.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from .sandbox import DEFAULT_MAX_EVENTS, NO_WINDOW, child_env, safe_name, write_files

GDB_SCRIPT = Path(__file__).with_name("c_gdb.py")
COMPILE_TIMEOUT = 45
MAX_OUTPUT = 60000
KEEP_BUILDS = 24
SOURCE_EXT = {"c": (".c",), "cpp": (".cpp", ".cc", ".cxx")}
HEADER_EXT = (".h", ".hpp", ".hh", ".hxx")
COMPILER = {"c": "gcc", "cpp": "g++"}
STANDARD = {"c": "-std=gnu11", "cpp": "-std=gnu++17"}
WRAP = "-Wl,--wrap=malloc,--wrap=calloc,--wrap=realloc,--wrap=free"
PATTERN = "-ftrivial-auto-var-init=pattern"   # memory never written shows as "?" instead of leftovers
_lock = threading.Lock()
_gdb_ok: bool | None = None
_toolchains: dict[str, dict | None] = {}

_BLOCKS = r"""
#define CODELENS_MAX 4096
struct codelens_block { void *p; size_t n; };
struct codelens_block codelens_blocks[CODELENS_MAX];
int codelens_nblocks = 0;
static void codelens_drop(void *p) {
    for (int i = codelens_nblocks - 1; i >= 0; i--)
        if (codelens_blocks[i].p == p) { codelens_blocks[i] = codelens_blocks[--codelens_nblocks]; return; }
}
static void codelens_note(void *p, size_t n) {
    if (!p) return;
    codelens_drop(p);
    if (codelens_nblocks < CODELENS_MAX) {
        codelens_blocks[codelens_nblocks].p = p;
        codelens_blocks[codelens_nblocks].n = n;
        codelens_nblocks++;
    }
}
#ifdef CODELENS_WRAP
void *__real_malloc(size_t n);
void *__real_calloc(size_t a, size_t b);
void *__real_realloc(void *p, size_t n);
void __real_free(void *p);
void *__wrap_malloc(size_t n) { void *p = __real_malloc(n); if (p) { memset(p, 0xFE, n); codelens_note(p, n); } return p; }
void *__wrap_calloc(size_t a, size_t b) { void *p = __real_calloc(a, b); codelens_note(p, a * b); return p; }
void *__wrap_realloc(void *q, size_t n) {
    void *p = __real_realloc(q, n);
    if (q && (p || n == 0)) codelens_drop(q);
    if (p) codelens_note(p, n);
    return p;
}
void __wrap_free(void *p) { if (p) codelens_drop(p); __real_free(p); }
#endif
"""

_QUIET = r"""
#ifdef _WIN32
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX);
#endif
    setvbuf(stdout, NULL, _IONBF, 0);
    setvbuf(stderr, NULL, _IONBF, 0);
"""

RUNTIME_C = r"""/* CodeLens AI - linked into traced C programs (see c_trace.py). */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifdef _WIN32
#include <windows.h>
#endif
""" + _BLOCKS + r"""
long long codelens_probe(void) {     /* how far input has been read (x4), bit 0: it ran out */
    long pos = ftell(stdin);
    if (pos < 0) pos = 0;
    return (long long) pos * 4 + (feof(stdin) ? 1 : 0);
}
__attribute__((constructor)) static void codelens_init(void) {""" + _QUIET + r"""}
"""

RUNTIME_CPP = r"""// CodeLens AI - linked into traced C++ programs (see c_trace.py).
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <new>
#ifdef _WIN32
#include <windows.h>
#include <io.h>
#define CODELENS_SEEK(fd) _lseeki64(fd, 0, SEEK_CUR)
#else
#include <unistd.h>
#define CODELENS_SEEK(fd) lseek(fd, 0, SEEK_CUR)
#endif
extern "C" {
""" + _BLOCKS + r"""
/* How far input has been read, and whether it ran out.  Bit 0: at the end.  Bit 1: cin has its own
   buffer (sync_with_stdio(false)); the rest then holds the file position and what is still unread. */
long long codelens_probe(void) {
    bool synced = std::ios_base::sync_with_stdio(true);   // libstdc++: only reports, never switches back on
    bool end = std::feof(stdin) || std::cin.eof();
    if (synced) {
        long long pos = std::ftell(stdin);
        if (pos < 0) pos = 0;
        return pos * 4 + (end ? 1 : 0);
    }
    std::cout.flush();
    long long fd = (long long) CODELENS_SEEK(0);
    long long unread = (long long) std::cin.rdbuf()->in_avail();
    if (fd < 0) fd = 0;
    if (unread < 0) unread = 0;
    if (unread > 1048575) unread = 1048575;
    return (fd * 1048576 + unread) * 4 + 2 + (end ? 1 : 0);
}
}
#ifdef CODELENS_WRAP
#define CODELENS_RAW_MALLOC __real_malloc
#define CODELENS_RAW_FREE __real_free
#else
#define CODELENS_RAW_MALLOC std::malloc
#define CODELENS_RAW_FREE std::free
#endif
static void *codelens_take(std::size_t n) {
    if (n == 0) n = 1;
    void *p = CODELENS_RAW_MALLOC(n);
    if (!p) throw std::bad_alloc();
    std::memset(p, 0xFE, n);
    codelens_note(p, n);
    return p;
}
static void codelens_give(void *p) noexcept { if (p) { codelens_drop(p); CODELENS_RAW_FREE(p); } }
void *operator new(std::size_t n) { return codelens_take(n); }
void *operator new[](std::size_t n) { return codelens_take(n); }
void *operator new(std::size_t n, const std::nothrow_t &) noexcept { try { return codelens_take(n); } catch (...) { return nullptr; } }
void *operator new[](std::size_t n, const std::nothrow_t &) noexcept { try { return codelens_take(n); } catch (...) { return nullptr; } }
void operator delete(void *p) noexcept { codelens_give(p); }
void operator delete[](void *p) noexcept { codelens_give(p); }
void operator delete(void *p, std::size_t) noexcept { codelens_give(p); }
void operator delete[](void *p, std::size_t) noexcept { codelens_give(p); }
namespace { struct CodelensInit { CodelensInit() {""" + _QUIET + r"""} } codelens_init; }
"""

DIAGNOSTIC = re.compile(
    r"^(?:.*?[\\/])?(?P<file>[\w.\- ]+\.(?:c|cc|cpp|cxx|h|hpp|hh|hxx)):(?P<line>\d+)(?::(?P<col>\d+))?:\s*"
    r"(?P<kind>fatal error|error|warning|note):\s*(?P<msg>.*)$")


# ------------------------------------------------------------ the toolchain
def gdb_ready() -> bool:
    """Is there a gdb on the PATH whose Python scripting works?"""
    global _gdb_ok
    if _gdb_ok is None:
        gdb = shutil.which("gdb")
        _gdb_ok = False
        if gdb:
            try:
                proc = subprocess.run([gdb, "-q", "-nx", "-batch", "-ex", "python print('codelens' + '-ok')"],
                                      capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL,
                                      creationflags=NO_WINDOW)
                _gdb_ok = "codelens-ok" in proc.stdout
            except (OSError, subprocess.SubprocessError):
                _gdb_ok = False
    return _gdb_ok


def can_trace(language: str) -> bool:
    return language in COMPILER and shutil.which(COMPILER[language]) is not None and gdb_ready()


def _cache_root() -> Path:
    root = Path(tempfile.gettempdir()) / "codelens_build"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _env() -> dict[str, str]:
    env = child_env()
    for tool in ("gcc", "gdb"):   # the program needs the compiler's runtime DLLs when it starts
        found = shutil.which(tool)
        if found:
            env["PATH"] = os.path.dirname(found) + os.pathsep + env.get("PATH", "")
    return env


def _call(cmd: list[str], cwd: str, timeout: float) -> tuple[int | None, str]:
    try:
        proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, env=_env(), stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
        return proc.returncode, (proc.stdout + proc.stderr)[:MAX_OUTPUT]
    except subprocess.TimeoutExpired:
        return None, ""
    except OSError as exc:
        return -1, str(exc)


def _toolchain(language: str) -> dict | None:
    """What this computer's compiler supports, and the compiled runtime to link in (built once, then reused)."""
    if language in _toolchains:
        return _toolchains[language]
    compiler = shutil.which(COMPILER[language])
    if compiler is None:
        _toolchains[language] = None
        return None
    source = RUNTIME_C if language == "c" else RUNTIME_CPP
    code, version = _call([compiler, "-dumpfullversion", "-dumpmachine"], os.getcwd(), 15)
    tag = hashlib.sha1((compiler + (version or "") + source).encode()).hexdigest()[:16]
    folder = _cache_root() / f"rt_{language}_{tag}"
    note = folder / "toolchain.json"
    if note.exists():
        try:
            info = json.loads(note.read_text(encoding="utf-8"))
            if Path(info["runtime"]).exists():
                _toolchains[language] = info
                return info
        except (OSError, ValueError, KeyError):
            pass
    folder.mkdir(parents=True, exist_ok=True)
    ext = "c" if language == "c" else "cpp"
    (folder / f"rt.{ext}").write_text(source, encoding="utf-8")
    probe = "#include <stdlib.h>\nint main(void) { int x; int *p = (int *) malloc(4); x = p ? 1 : 0; free(p); return x - 1; }\n"
    (folder / f"probe.{ext}").write_text(probe, encoding="utf-8")
    exe = "probe.exe" if os.name == "nt" else "probe"
    info = None
    for wrap in (True, False):
        define = ["-DCODELENS_WRAP"] if wrap else []
        code, _ = _call([compiler, "-O1", "-c", f"rt.{ext}", "-o", "rt.o", *define], str(folder), COMPILE_TIMEOUT)
        if code != 0:
            continue
        link = [WRAP] if wrap else []
        code, _ = _call([compiler, "-g", f"probe.{ext}", "rt.o", *link, "-o", exe], str(folder), COMPILE_TIMEOUT)
        if code == 0:
            code, _ = _call([compiler, "-g", PATTERN, "-c", f"probe.{ext}", "-o", "probe.o"], str(folder), COMPILE_TIMEOUT)
            prefix = Path(compiler).resolve().parent.parent
            printers = [str(p) for p in list(prefix.glob("share/gcc-*/python")) + list(Path("/usr/share").glob("gcc*/python"))
                        if (p / "libstdcxx").is_dir()]
            info = {"compiler": compiler, "runtime": str(folder / "rt.o"), "wrap": wrap, "pattern": code == 0,
                    "tag": tag, "printers": printers}
            break
    if info is not None:
        note.write_text(json.dumps(info), encoding="utf-8")
    _toolchains[language] = info
    return info


# -------------------------------------------------------------- compiling
def _diagnostics(text: str, main_name: str) -> list[dict]:
    found = []
    for raw in text.splitlines():
        match = DIAGNOSTIC.match(raw.strip())
        if not match or not match.group("msg"):
            continue
        severity = match.group("kind").replace("fatal ", "")
        if severity == "note":
            continue
        message = match.group("msg").strip()
        own = match.group("file").lower() == main_name.lower()
        found.append({"line": int(match.group("line")) if own else None,
                      "column": int(match.group("col")) if match.group("col") and own else None,
                      "severity": severity,
                      "message": message if own else f"{match.group('file')}, line {match.group('line')}: {message}"})
    return found


def _main_name(language: str, filename: str | None) -> str:
    name = safe_name(filename or "") or ""
    return name if name.lower().endswith(SOURCE_EXT[language]) else f"main.{'c' if language == 'c' else 'cpp'}"


def _build(language: str, main_name: str, code: str, files: dict[str, str] | None, tool: dict) -> dict:
    """Compile the program (or find the build of exactly this program from an earlier run)."""
    project = {main_name: code}
    for name, text in list((files or {}).items())[:20]:
        base = safe_name(name)
        if base and isinstance(text, str) and base.lower() != main_name.lower() \
                and base.lower().endswith(SOURCE_EXT[language] + HEADER_EXT):
            project[base] = text
    digest = hashlib.sha1(json.dumps([language, tool["tag"], sorted(project.items())]).encode()).hexdigest()[:20]
    folder = _cache_root() / digest
    exe = folder / ("prog.exe" if os.name == "nt" else "prog")
    notes = folder / "build.json"
    # only the file in the editor is stepped through; the project's other files run like a library
    sources = [str(folder / main_name)]
    with _lock:
        if exe.exists() and notes.exists():
            try:
                saved = json.loads(notes.read_text(encoding="utf-8"))
                os.utime(folder, None)
                return {"exe": str(exe), "sources": sources, "warnings": saved.get("warnings", []), "error": None}
            except (OSError, ValueError):
                pass
        folder.mkdir(parents=True, exist_ok=True)
        for name, text in project.items():
            (folder / name).write_text(text, encoding="utf-8", newline="\n")
        units = [name for name in project if name.lower().endswith(SOURCE_EXT[language])]
        cmd = [tool["compiler"], "-g", "-O0", "-fno-omit-frame-pointer", STANDARD[language], "-Wall",
               *([PATTERN] if tool["pattern"] else []), *units, tool["runtime"],
               *([WRAP] if tool["wrap"] else []), "-lm", "-o", exe.name]
        status, output = _call(cmd, str(folder), COMPILE_TIMEOUT)
        diagnostics = _diagnostics(output, main_name)
        if status != 0:
            shutil.rmtree(folder, ignore_errors=True)
            if status is None:
                return {"error": {"type": "Timeout", "line": None, "message": "Compilation took too long."},
                        "output": "", "diagnostics": []}
            first = next((d for d in diagnostics if d["severity"] == "error"), None)
            lines = [ln for ln in output.strip().splitlines() if ln.strip()]
            return {"error": {"type": "CompileError", "line": first["line"] if first else None,
                              "message": first["message"] if first else (lines[-1][:300] if lines else "The compiler failed.")},
                    "output": output, "diagnostics": diagnostics}
        notes.write_text(json.dumps({"warnings": diagnostics}), encoding="utf-8")
        _evict(folder)
    return {"exe": str(exe), "sources": sources, "warnings": diagnostics, "error": None}


def _evict(keep: Path) -> None:
    """Old builds are thrown away; the newest few stay so that answering an input() does not recompile."""
    try:
        builds = [p for p in _cache_root().iterdir() if p.is_dir() and not p.name.startswith("rt_") and p != keep]
        builds.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for old in builds[KEEP_BUILDS:]:
            shutil.rmtree(old, ignore_errors=True)
    except OSError:
        pass


# ------------------------------------------------------------------ running
def _empty(status: str, error: dict | None, **extra) -> dict:
    return {"status": status, "events": [], "final": None, "stdout": "", "error": error,
            "output_truncated": False, "inputs_used": [], "inputs_given": 0, "duration_ms": 0,
            "input_spans": [], "waiting": None, "images": [], **extra}


def trace_c(code: str, stdin: str = "", *, language: str = "c", max_events: int = DEFAULT_MAX_EVENTS,
            deadline: float = 10.0, interactive: bool = False, files: dict[str, str] | None = None,
            filename: str | None = None) -> dict:
    """Compile and trace a C or C++ program; returns the raw result ``build_trace`` understands.

    Statuses: ok | error | compile_error | step_limit | timeout | needs_input | crash | unavailable.
    """
    started = time.perf_counter()
    gdb = shutil.which("gdb")
    tool = _toolchain(language) if language in COMPILER else None
    if tool is None or gdb is None or not gdb_ready():
        missing = COMPILER.get(language, language) if tool is None else "gdb (with Python support)"
        return _empty("unavailable", {"type": "ToolchainMissing", "line": None, "traceback": [],
                                      "message": f"Tracing {language.upper()} needs {missing} on the PATH of this machine."})
    main_name = _main_name(language, filename)
    built = _build(language, main_name, code, files, tool)
    if built["error"]:
        error = {"traceback": [], **built["error"]}
        return _empty("timeout" if error["type"] == "Timeout" else "compile_error", error,
                      stderr=built.get("output", ""), diagnostics=built.get("diagnostics", []))

    text = stdin.replace("\r\n", "\n").replace("\r", "\n")
    if text and not text.endswith("\n"):
        text += "\n"          # a typed line always ends with Enter
    lines = text.split("\n")[:-1] if text else []
    with tempfile.TemporaryDirectory(prefix="codelens_") as run:
        write_files(run, files)           # data files the program opens (its sources are in the build folder)
        box = os.path.join(run, ".codelens")
        os.mkdir(box)
        with open(os.path.join(box, "in.txt"), "wb") as fh:
            # Windows' text mode only reports the read position correctly for CRLF line ends
            fh.write(text.replace("\n", "\r\n" if os.name == "nt" else "\n").encode("utf-8"))
        out_path = os.path.join(box, "out.txt")
        result_path = os.path.join(box, "result.json")
        config = {"sources": built["sources"], "language": language, "stdin": os.path.join(box, "in.txt"),
                  "stdout": out_path, "stdin_arg": ".codelens/in.txt", "stdout_arg": ".codelens/out.txt",
                  "result": result_path, "max_events": max_events, "deadline": deadline, "interactive": interactive,
                  "printers": tool.get("printers", [])}
        config_path = os.path.join(box, "config.json")
        with open(config_path, "w", encoding="utf-8") as fh:
            json.dump(config, fh)
        env = _env()
        env["CODELENS_C_TRACE"] = config_path
        stderr = ""
        try:
            proc = subprocess.run([gdb, "-q", "-nx", "-batch", "-x", str(GDB_SCRIPT), built["exe"]],
                                  cwd=run, env=env, capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=deadline + 8, stdin=subprocess.DEVNULL,
                                  creationflags=NO_WINDOW)
            stderr = proc.stderr
        except subprocess.TimeoutExpired:
            _kill_stray(os.path.basename(built["exe"]), run)
        raw = None
        if os.path.exists(result_path):
            try:
                with open(result_path, encoding="utf-8") as fh:
                    raw = json.load(fh)
            except (OSError, ValueError):
                raw = None
        data = b""
        try:
            with open(out_path, "rb") as fh:
                data = fh.read(2_000_000)
        except OSError:
            pass
    if raw is None:
        tail = [ln for ln in stderr.strip().splitlines() if ln.strip()]
        if tail:
            return _empty("crash", {"type": "RuntimeCrash", "line": None, "traceback": [], "message": tail[-1][:300]})
        return _empty("timeout", None)
    result = _assemble(raw, data, lines)
    result["diagnostics"] = built["warnings"]
    result["duration_ms"] = round((time.perf_counter() - started) * 1000, 1)
    return result


def _kill_stray(exe_name: str, run_dir: str) -> None:
    """gdb was killed by the timeout: on Windows the traced program can outlive it."""
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/F", "/IM", exe_name], capture_output=True, timeout=10, creationflags=NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            pass


def _assemble(raw: dict, data: bytes, lines: list[str]) -> dict:
    """Turn byte offsets into character offsets and write each typed line into the output where it was read."""
    counted: dict[int, int] = {}

    def chars(nbytes: int) -> int:
        if nbytes not in counted:
            piece = data[:nbytes].decode("utf-8", "replace")
            if piece.endswith("\r"):
                piece = piece[:-1]
            counted[nbytes] = len(piece.replace("\r\n", "\n"))
        return counted[nbytes]

    text = data.decode("utf-8", "replace").replace("\r\n", "\n")
    pieces, spans, marks = [], [], []     # marks: (index of the first event that already has the line, characters added)
    position = shift = 0
    for echo in raw.get("echoes") or []:
        at = max(position, min(chars(echo["at"]), len(text)))
        line = lines[echo["line"]] if echo["line"] < len(lines) else ""
        pieces.append(text[position:at])
        position = at
        spans.append([at + shift, at + shift + len(line)])
        pieces.append(line + "\n")
        shift += len(line) + 1
        marks.append((echo.get("n", 0), shift))
    pieces.append(text[position:])
    stdout = "".join(pieces)
    truncated = len(stdout) > MAX_OUTPUT
    if truncated:
        stdout = stdout[:MAX_OUTPUT]

    events = raw.get("events") or []
    mark = added = 0
    for index, event in enumerate(events):
        while mark < len(marks) and marks[mark][0] <= index:
            added = marks[mark][1]
            mark += 1
        event["out"] = min(chars(event.get("out", 0)) + added, len(stdout))
    final = raw.get("final")
    if final is not None:
        final = {"frames": final["frames"], "out": len(stdout), "inp": raw.get("touched", 0)}
    status = raw["status"]
    waiting = None
    if status == "needs_input":
        waiting = {"prompt": stdout.rsplit("\n", 1)[-1]}
    error = raw.get("error")
    if error is not None:
        error.setdefault("traceback", [])
    return {"status": status, "events": events, "final": final, "stdout": stdout, "error": error,
            "output_truncated": truncated, "inputs_used": lines[: raw.get("touched", 0)],
            "inputs_given": len(lines), "input_spans": [s for s in spans if s[1] <= len(stdout)],
            "waiting": waiting, "images": [], "exit_code": raw.get("exit_code"),
            "duration_ms": raw.get("duration_ms", 0)}
