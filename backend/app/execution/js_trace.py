"""Step-by-step tracing of JavaScript (Node.js) programs.

``trace_js`` runs a learner's script in a separate Node process and returns the
same raw structure the Python tracer (``tracer_runtime.py``) writes, so that
``trace.build_trace(raw, code)`` turns it into the steps the interface shows.

How it works (see ``js_tracer.mjs``, which runs inside Node):

* the program runs on Node's main thread as a classic script called ``main.js``
  (CommonJS style: ``require``, ``module`` and ``exports`` are provided);
* a worker thread drives V8's debugger through ``node:inspector``, with a
  breakpoint on every break location of the learner's script - Node's own code
  and library code are never stopped in;
* at each stop the call stack becomes ``line`` / ``call`` / ``return`` /
  ``exception`` events with a snapshot of the variables;
* stdout and stderr are written to a file unbuffered, so the output position
  of every event is exact; stdin is fed from the text given.

Standard input.  The given text is what the program reads through
``fs.readFileSync(0)`` / ``fs.readSync(0, ...)`` or through ``process.stdin``
(``readline``, ``readline/promises``, ``'data'`` / ``'readable'`` events), one
line per turn of the event loop.  What was read is not echoed into the output.

``needs_input`` (only with ``interactive=True``) is reported in two cases:

* a synchronous read (``readFileSync(0)``, ``readSync(0)``) finds every given
  line already consumed - the run stops at that call, like Python's ``input()``;
* every given line was delivered through ``process.stdin``, the program still
  listens on it, and nothing else is left for it to do.

An interactive run never signals end-of-input on ``process.stdin``, so a
program that waits for the *end* of its input before working (``'end'`` /
``'close'`` handlers, ``for await (const line of rl)``) keeps asking; such
programs need ``interactive=False`` and their whole input.

Only Node built-ins and the Python standard library are used.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .sandbox import NO_WINDOW, child_env, safe_name, write_files

RUNTIME = Path(__file__).with_name("js_tracer.mjs")

DEFAULT_MAX_EVENTS = 1500
DEFAULT_DEADLINE = 8.0
MAX_OUTPUT = 60000
STARTUP_ALLOWANCE = 5.0   # seconds on top of the deadline for Node to start and to write its result
NODE_FLAGS = ("--no-warnings", "--max-old-space-size=512")
SCRIPT_NAME = "main.js"
SCRIPT_ENDINGS = (".js", ".mjs", ".cjs")


def can_trace() -> bool:
    """True when JavaScript can be stepped through on this computer (node is on the PATH)."""
    return shutil.which("node") is not None


def trace_js(code: str, stdin: str = "", *, max_events: int = DEFAULT_MAX_EVENTS,
             deadline: float = DEFAULT_DEADLINE, interactive: bool = False,
             files: dict[str, str] | None = None, filename: str | None = None) -> dict:
    """Run ``code`` under the debugger and return the raw trace.

    ``status`` is one of ``ok``, ``error`` (uncaught exception), ``compile_error``
    (syntax error; ``diagnostics`` is added), ``step_limit`` (``max_events`` reached),
    ``timeout`` (``deadline`` seconds exceeded), ``needs_input`` (only with
    ``interactive``: the given stdin lines are used up and the program waits for more)
    and ``unavailable`` (Node is not installed).

    ``files`` are the other files of the learner's project (name -> text).  They are put in
    the directory the program runs in, so ``require('./helper')`` and
    ``fs.readFileSync('data.txt')`` work.  Only the script itself is stepped through: code in
    a required file runs like library code.  ``filename`` is the name the learner gave the
    script; it is used in ``__filename`` and in stack traces when it is a plain .js name.
    """
    lines = stdin.splitlines()
    node = shutil.which("node")
    if node is None:
        return _empty("unavailable", {"type": "ToolchainMissing", "line": None, "traceback": [],
                                      "message": "JavaScript needs node on the PATH of this machine."},
                      inputs_given=len(lines))
    script = safe_name(filename or "") or SCRIPT_NAME
    if not script.lower().endswith(SCRIPT_ENDINGS):
        script = SCRIPT_NAME

    result = None
    stdout = ""
    timed_out = False
    with tempfile.TemporaryDirectory(prefix="codelens_js_") as tmp:
        # The program gets a directory of its own; the tracer's files stay outside it, where a
        # project file called result.json or stdout.txt cannot collide with them.
        run_dir = os.path.join(tmp, "run")
        os.mkdir(run_dir)
        written = set(write_files(run_dir, files))
        # classes defined in the project's other scripts are shown as objects, like the script's own
        sources = [text for name, text in (files or {}).items()
                   if isinstance(text, str) and safe_name(name) in written
                   and safe_name(name).lower().endswith(SCRIPT_ENDINGS)]
        payload_path = os.path.join(tmp, "payload.json")
        result_path = os.path.join(tmp, "result.json")
        out_path = os.path.join(tmp, "stdout.txt")
        with open(payload_path, "w", encoding="utf-8") as fh:
            json.dump({"code": code, "stdin": stdin, "lines": lines, "max_events": max_events,
                       "deadline": deadline, "interactive": interactive, "max_output": MAX_OUTPUT,
                       "script": script, "sources": sources,
                       "out_path": out_path, "result_path": result_path}, fh)
        env = child_env()
        for name in ("NODE_OPTIONS", "NODE_DEBUG", "NODE_INSPECT_RESUME_ON_START", "FORCE_COLOR"):
            env.pop(name, None)   # nothing the caller's shell set may reach the traced process
        env["NO_COLOR"] = "1"     # the output is shown as plain text: no ANSI colour codes in it
        env["NODE_DISABLE_COLORS"] = "1"
        proc = subprocess.Popen(
            [node, *NODE_FLAGS, str(RUNTIME), payload_path], cwd=run_dir, env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            creationflags=NO_WINDOW)
        try:
            try:
                # The runtime enforces the deadline itself and writes what it has; this is the backstop.
                _, err = proc.communicate(timeout=deadline + STARTUP_ALLOWANCE)
            except subprocess.TimeoutExpired:
                timed_out = True
                proc.kill()
                _, err = proc.communicate()
        finally:
            if proc.poll() is None:   # never leave a Node process behind
                proc.kill()
                proc.wait()
        stderr = (err or b"").decode("utf-8", "replace")
        if os.path.exists(out_path):
            with open(out_path, encoding="utf-8", errors="replace", newline="") as fh:
                stdout = fh.read()
        if os.path.exists(result_path):
            try:
                with open(result_path, encoding="utf-8") as fh:
                    result = json.load(fh)
            except (OSError, ValueError):
                result = None

    if result is None:
        # No result was written: the backstop fired, or the program took the whole process down
        # (process.abort(), process.kill(process.pid), out of memory).
        if timed_out:
            raw = _empty("timeout", None, inputs_given=len(lines))
        else:
            raw = _empty("error", {"type": "RuntimeCrash", "line": None, "traceback": [],
                                   "message": _crash_message(stderr, proc.returncode)},
                         inputs_given=len(lines))
        raw["stdout"] = stdout
        return raw

    consumed = min(int(result.pop("inp", 0) or 0), len(lines))
    result.pop("out", None)
    status = result.get("status", "error")
    raw = {
        "status": status,
        "events": result.get("events") or [],
        "final": result.get("final"),
        "stdout": stdout,
        "output_truncated": bool(result.get("output_truncated")),
        "error": result.get("error"),
        "inputs_used": lines[:consumed],
        "inputs_given": len(lines),
        "input_spans": [],
        "waiting": {"prompt": stdout.rsplit("\n", 1)[-1]} if status == "needs_input" else None,
        "work": result.get("work") or {"lines": 0, "calls": 0},
        "duration_ms": result.get("duration_ms", 0),
    }
    if result.get("diagnostics"):
        raw["diagnostics"] = result["diagnostics"]
    return raw


def _crash_message(stderr: str, returncode: int | None) -> str:
    rows = [row.strip() for row in stderr.splitlines() if row.strip()]
    named = next((row for row in rows if "FATAL ERROR" in row or "Error:" in row), None)
    text = f"The JavaScript runtime stopped unexpectedly (exit code {returncode})."
    return f"{text} {named[:240]}" if named else text


def _empty(status: str, error: dict | None, *, inputs_given: int = 0) -> dict:
    return {"status": status, "events": [], "final": None, "stdout": "", "error": error,
            "output_truncated": False, "inputs_used": [], "inputs_given": inputs_given, "duration_ms": 0,
            "input_spans": [], "waiting": None, "work": {"lines": 0, "calls": 0}}
