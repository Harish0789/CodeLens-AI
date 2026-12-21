"""Step-by-step tracing of Java programs.

``trace_java`` runs a learner's Java program under the JDK's own debugger
interface (JDI) and returns the same raw structure ``tracer_runtime.py`` writes
for Python - events with a snapshot of the call stack and variables, the output
so far, the error - so ``trace.build_trace(raw, code)`` turns it into steps
without knowing which language ran.

The work is done by ``JavaTracer.java`` (next to this file): one JVM that
compiles the program, starts it in a second JVM and follows it line by line.
That helper is compiled once per JDK and kept in the system temp directory.

How a Java program is mapped onto the Python-shaped trace:

* frame 0, ``<module>``, holds the static fields (``Other.field`` for classes
  other than the main one).  Its line is the header of ``main``; the trace opens
  with one ``line`` event there, so the first step reads "main is called";
* every method of the learner's classes is a frame with ``call`` / ``return``
  events - ``main`` too (always frame 1), constructors under the name of their
  class, static initialisers as ``<clinit>``, lambda bodies as ``<lambda>``.
  Instance methods have a local called ``this``.  A void method returns
  ``{"t": "void", "r": "void"}``;
* only the main thread is traced, and only code the learner wrote (not the JDK,
  not constructors or enum plumbing the compiler generated).

Like the Python sandbox this is a best-effort arrangement for a local learning
tool: the program runs with a time limit, a step limit and a memory limit, in
an empty working directory, but it is not a security boundary.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from .sandbox import NO_WINDOW, child_env, safe_name, write_files

TRACER_SOURCE = Path(__file__).with_name("JavaTracer.java")
TRACER_CLASS = "JavaTracer"
CACHE_NAME = "codelens_java_tracer"

DEFAULT_MAX_EVENTS = 1500
DEFAULT_DEADLINE = 10.0
BUILD_TIMEOUT = 120.0      # compiling the tracer itself (once per JDK)
GRACE = 30.0               # javac and two JVM start-ups, on top of the program's own deadline
STALE_AFTER = 14 * 86400   # tracer builds of other versions are removed after two weeks
JVM_FLAGS = ["-XX:+UseSerialGC", "-XX:TieredStopAtLevel=1", "-Xshare:auto", "-Xmx512m"]
# Options a JVM picks up from the environment would print banners into the learner's output.
JVM_ENV = ("JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS", "CLASSPATH")

PROBE_TIMEOUT = 1.5        # "java --list-modules" normally answers in about 0.2 s
PROBE_RETRY = 60.0         # a probe that failed to run is repeated after this many seconds
PROBE_MEMO = 15.0          # seconds can_trace() answers from memory, without looking at the disk
RECENT = ""                # key of that last answer in _probed

_lock = threading.Lock()
_ready: dict[str, dict] = {}
_probe_lock = threading.Lock()
_probed: dict[str, tuple[bool, float]] = {}   # JDK (or RECENT) -> (can trace, valid until / ask again after)


class TracerSetupError(RuntimeError):
    """The JDK is there but the tracer could not be prepared."""


def trace_java(code: str, stdin: str = "", *, max_events: int = DEFAULT_MAX_EVENTS,
               deadline: float = DEFAULT_DEADLINE, interactive: bool = False,
               echo_input: bool = False, files: dict[str, str] | None = None,
               filename: str | None = None) -> dict:
    """Run ``code`` (one Java source file) with tracing and return the raw result.

    ``status`` is one of ok | error | compile_error | step_limit | timeout |
    needs_input | unavailable.  ``needs_input`` only occurs with
    ``interactive=True``: every line of ``stdin`` was read and the program asks
    for another one.  ``deadline`` limits the run of the program itself; compiling
    and starting the JVMs comes on top.  Never raises for anything the program does.

    ``echo_input`` (off by default) writes every input line into ``stdout`` at the
    point where the program read it and reports its position in ``input_spans`` -
    what the Python tracer does, so the output reads like a terminal session.

    ``files`` are the other files of the learner's project (name -> text), as
    runners.run takes them: ``.java`` files are compiled along and run like library
    code (only the lines of ``code`` are stepped through, their frames are not
    shown), and every file can be opened by its name - the run directory is the
    working directory.  ``filename`` is what the learner called this file; a
    project file of that name is ignored, and it names the compilation unit when
    the program has no public class that dictates the name.
    """
    started = time.perf_counter()
    try:
        tools = _toolchain()
    except TracerSetupError as exc:
        return _empty("unavailable", {"type": "TracerSetupFailed", "message": str(exc)[:400],
                                      "line": None, "traceback": []})
    if tools is None:
        return _empty("unavailable", {
            "type": "ToolchainMissing", "line": None, "traceback": [],
            "message": "Java tracing needs a JDK (javac and java) on the PATH of this machine."})

    lines = stdin.splitlines()
    log_tail = ""
    raw = None
    with tempfile.TemporaryDirectory(prefix="codelens_java_", ignore_cleanup_errors=True) as tmp:
        source_path = os.path.join(tmp, "source.txt")
        stdin_path = os.path.join(tmp, "stdin.txt")
        result_path = os.path.join(tmp, "result.json")
        log_path = os.path.join(tmp, "tracer.log")
        with open(source_path, "wb") as fh:
            fh.write(code.encode("utf-8", "replace"))
        with open(stdin_path, "wb") as fh:   # one line per input line, each ended by \n
            fh.write("".join(line + "\n" for line in lines).encode("utf-8", "replace"))
        run_dir = os.path.join(tmp, "run")   # the program's working directory
        os.mkdir(run_dir)
        write_files(run_dir, files)          # other classes are compiled along, data files are found by name
        command = [tools["java"], *JVM_FLAGS, "-cp", tools["classes"], TRACER_CLASS,
                   source_path, stdin_path, result_path, tmp,
                   str(max(int(max_events), 0)), repr(max(float(deadline), 0.1)),
                   "1" if interactive else "0", "1" if echo_input else "0",
                   safe_name(filename or "") or ""]
        with open(log_path, "wb") as log:
            try:
                proc = subprocess.Popen(command, cwd=tmp, env=_jvm_env(), stdin=subprocess.DEVNULL,
                                        stdout=log, stderr=subprocess.STDOUT, **_spawn_options())
            except OSError as exc:
                return _empty("unavailable", {"type": "TracerError", "line": None, "traceback": [],
                                              "message": f"Java could not be started: {exc}"[:400]})
            try:
                proc.wait(timeout=float(deadline) + GRACE)
            except subprocess.TimeoutExpired:
                pass
            finally:
                _stop(proc, os.path.join(tmp, "target.pid"))   # no JVM survives this call
        if os.path.exists(result_path):
            try:
                with open(result_path, encoding="utf-8") as fh:
                    raw = json.load(fh)
            except (OSError, ValueError):
                raw = None
        if raw is None:
            try:
                with open(log_path, encoding="utf-8", errors="replace") as fh:
                    log_tail = fh.read().strip()
            except OSError:
                pass

    if raw is None:
        if log_tail:
            reason = next((ln.strip() for ln in log_tail.splitlines() if ln.strip()), "")
            raw = _empty("unavailable", {"type": "TracerError", "line": None, "traceback": [],
                                         "message": ("The Java tracer failed: " + reason)[:400]})
        else:
            raw = _empty("timeout", None)
    for key, value in _empty(raw.get("status", "unavailable"), None).items():
        raw.setdefault(key, value)
    raw["inputs_given"] = len(lines)
    raw["duration_ms"] = round((time.perf_counter() - started) * 1000, 1)
    return raw


def can_trace() -> bool:
    """True when Java programs can be traced here: javac, java and the JDK's debug module (jdk.jdi).

    Cheap enough for a health check: the last answer is reused for a few seconds without touching
    the disk, the answer for a JDK is remembered, and finding it out takes one start of ``java``
    at most (none when the tracer has been built before).  The tracer itself is only compiled by
    the first trace.
    """
    now = time.monotonic()
    recent = _probed.get(RECENT)
    if recent is not None and now < recent[1]:
        return recent[0]
    with _probe_lock:
        answer = _probe(now)
        _probed[RECENT] = (answer, now + PROBE_MEMO)
        return answer


def _probe(now: float) -> bool:
    javac, java = shutil.which("javac"), shutil.which("java")
    if not javac or not java:
        return False
    try:
        stat = os.stat(javac)
    except OSError:
        return False
    key = f"{javac}|{java}|{stat.st_size}|{stat.st_mtime_ns}"
    known = _probed.get(key)
    if known is not None and (known[0] or now < known[1]):
        return known[0]
    answer, ask_again = False, float("inf")
    try:
        built = (_cache_root(_build_key(javac)) / "ready.json").is_file()
    except TracerSetupError:
        built = False
    if built:
        answer = True     # this JDK has compiled the tracer before: everything it needs is there
    else:
        try:
            listed = subprocess.run([java, "--list-modules"], env=_jvm_env(), capture_output=True,
                                    text=True, encoding="utf-8", errors="replace", timeout=PROBE_TIMEOUT,
                                    stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
            modules = {line.split("@")[0].strip() for line in listed.stdout.splitlines()}
            answer = listed.returncode == 0 and {"jdk.jdi", "jdk.compiler"} <= modules
        except subprocess.TimeoutExpired:
            # A first start can be slow (cold disk).  javac and java are there, which nearly always
            # means a full JDK: say yes for now and look again shortly; should it be wrong, the
            # trace itself answers "unavailable".
            answer = None
        except (OSError, subprocess.SubprocessError):
            ask_again = now + PROBE_RETRY     # java could not be started at all: ask again later
    if answer is None:
        _probed[key] = (False, now)           # not remembered as known
        return True
    _probed[key] = (answer, ask_again)
    return answer


def _empty(status: str, error: dict | None) -> dict:
    return {"status": status, "events": [], "final": None, "stdout": "", "error": error,
            "output_truncated": False, "inputs_used": [], "inputs_given": 0, "duration_ms": 0,
            "input_spans": [], "waiting": None}


def _jvm_env() -> dict[str, str]:
    return {k: v for k, v in child_env().items() if k.upper() not in JVM_ENV}


def _spawn_options() -> dict:
    if os.name == "nt":
        return {"creationflags": NO_WINDOW}
    return {"start_new_session": True}   # its own process group, so the whole group can be stopped


def _stop(proc: subprocess.Popen, pid_file: str) -> None:
    """Make sure neither the tracer nor the learner's program is left running.

    Normally there is nothing to do: the tracer stops the program before it exits
    with code 0.  Anything else (it hung, crashed or was killed) is cleaned up here.
    """
    if proc.poll() == 0:
        return
    if proc.poll() is None:
        try:
            if os.name == "nt":   # the tracer and everything it started
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True,
                               timeout=15, creationflags=NO_WINDOW)
            else:
                os.killpg(proc.pid, signal.SIGKILL)
        except (OSError, subprocess.SubprocessError):
            pass
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
    try:   # the program's own JVM, in case it outlived the tracer
        with open(pid_file, encoding="ascii") as fh:
            target = int(fh.read().strip())
    except (OSError, ValueError):
        return
    try:
        if os.name == "nt":   # the image filter guards against a process id that was reused
            subprocess.run(["taskkill", "/PID", str(target), "/T", "/F", "/FI", "IMAGENAME eq java.exe"],
                           capture_output=True, timeout=15, creationflags=NO_WINDOW)
        else:
            os.kill(target, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass


# ------------------------------------------------------------------ the tracer build
def _build_key(javac: str) -> str:
    """Names one build of the tracer: this version of JavaTracer.java compiled by this JDK."""
    try:
        source = TRACER_SOURCE.read_bytes()
        stat = os.stat(javac)
    except OSError as exc:
        raise TracerSetupError(f"cannot read the Java tracer: {exc}") from exc
    stamp = f"|{javac}|{stat.st_size}|{stat.st_mtime_ns}".encode("utf-8", "replace")
    return hashlib.sha256(source + stamp).hexdigest()[:20]


def _cache_root(key: str) -> Path:
    return Path(tempfile.gettempdir()) / CACHE_NAME / key


def _toolchain() -> dict | None:
    """Paths of the real ``java`` and of the compiled tracer; None without a JDK."""
    javac, java = shutil.which("javac"), shutil.which("java")
    if not javac or not java:
        return None
    key = _build_key(javac)
    root = _cache_root(key)
    marker = root / "ready.json"
    with _lock:
        tools = _ready.get(key)
        if tools is None or not marker.is_file():   # also when the temp directory was cleaned meanwhile
            if not marker.is_file():
                _build(root, javac, java)
            try:
                info = json.loads(marker.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise TracerSetupError(f"the compiled Java tracer is unreadable: {exc}") from exc
            real = info.get("java")
            tools = {"java": real if real and os.path.isfile(real) else java,
                     "classes": str(root / "classes")}
            _ready.clear()
            _ready[key] = tools
        return tools


def _build(root: Path, javac: str, java: str) -> None:
    """Compile JavaTracer.java into ``root`` (built aside, then moved into place in one step)."""
    parent = root.parent
    try:
        parent.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix=root.name + ".build-", dir=parent))
    except OSError as exc:
        raise TracerSetupError(f"cannot create the tracer cache in {parent}: {exc}") from exc
    try:
        classes = work / "classes"
        classes.mkdir()
        done = _tool([javac, "-encoding", "UTF-8", "-nowarn", "-d", str(classes), str(TRACER_SOURCE)], work)
        if done.returncode != 0:
            detail = (done.stderr or done.stdout or "").strip().splitlines()
            raise TracerSetupError("javac could not compile the Java tracer: "
                                   + (detail[0] if detail else f"exit code {done.returncode}"))
        # ``java`` on the PATH may be a launcher stub that starts the real one as a child
        # process; asking for java.home once gives the real executable for every later run.
        home = _tool([java, "-cp", str(classes), TRACER_CLASS, "--home"], work)
        real = ""
        if home.returncode == 0 and home.stdout.strip():
            candidate = Path(home.stdout.strip()) / "bin" / ("java.exe" if os.name == "nt" else "java")
            real = str(candidate) if candidate.is_file() else ""
        (work / "ready.json").write_text(json.dumps({"java": real}), encoding="utf-8")
        try:
            os.replace(work, root)
        except OSError:
            if not (root / "ready.json").is_file():   # not a lost race with another build
                raise
    except OSError as exc:
        raise TracerSetupError(f"cannot prepare the Java tracer: {exc}") from exc
    finally:
        shutil.rmtree(work, ignore_errors=True)
    _prune(parent, keep=root.name)


def _tool(command: list[str], cwd: Path) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(command, cwd=cwd, env=_jvm_env(), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=BUILD_TIMEOUT,
                              stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired as exc:
        raise TracerSetupError(f"{os.path.basename(command[0])} did not finish in time") from exc
    except OSError as exc:
        raise TracerSetupError(f"cannot start {command[0]}: {exc}") from exc


def _prune(parent: Path, keep: str) -> None:
    """Remove tracer builds that belong to older versions of JavaTracer.java or of the JDK."""
    now = time.time()
    try:
        entries = list(parent.iterdir())
    except OSError:
        return
    for entry in entries:
        try:
            if entry.name != keep and now - entry.stat().st_mtime > STALE_AFTER:
                shutil.rmtree(entry, ignore_errors=True)
        except OSError:
            pass
