"""Execution Engine - runs learner programs in a controlled child process.

Python programs are executed by ``tracer_runtime.py`` inside a separate,
isolated interpreter (``python -I``) with:

* a wall-clock deadline and a hard parent-side timeout,
* a cap on recorded trace events (so infinite loops yield a *truncated trace*
  instead of hanging),
* an optional import allow-list and restricted builtins in strict mode,
* an environment stripped of anything that looks like a credential.

This is a best-effort sandbox for a local learning tool, not a security
boundary for hostile multi-tenant use.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

RUNTIME = Path(__file__).with_name("tracer_runtime.py")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
SECRET_MARKERS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL")

DEFAULT_MAX_EVENTS = 1500
DEFAULT_DEADLINE = 8.0   # seconds; importing a large library takes a noticeable part of this


def sandbox_strict() -> bool:
    """CODELENS_SANDBOX=strict brings back the import allow-list and withholds open()/eval()/exec()."""
    return os.environ.get("CODELENS_SANDBOX", "").strip().lower() == "strict"


def child_env() -> dict[str, str]:
    """The parent environment minus anything that looks like a secret."""
    return {k: v for k, v in os.environ.items()
            if not any(marker in k.upper() for marker in SECRET_MARKERS)}


def safe_name(name: str) -> str | None:
    """A project file name that is safe to create inside the run directory (no folders, no tricks)."""
    base = os.path.basename(str(name).replace("\\", "/")).strip()
    if not base or base.startswith(".") or base in ("payload.json", "result.json") or len(base) > 80:
        return None
    return base if all(ch.isalnum() or ch in "._- " for ch in base) else None


def write_files(folder: str, files: dict[str, str] | None) -> list[str]:
    """Put the other files of the learner's project next to the program so it can import / open them."""
    written = []
    for name, content in list((files or {}).items())[:20]:
        base = safe_name(name)
        if base is None or not isinstance(content, str) or len(content) > 400_000:
            continue
        with open(os.path.join(folder, base), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        written.append(base)
    return written


def python_command(strict: bool) -> list[str]:
    """Strict mode: this app's own interpreter, isolated. Otherwise the computer's Python, so that the
    packages the learner has installed (numpy, matplotlib ...) can be imported as usual."""
    if strict:
        return [sys.executable, "-I", "-X", "utf8"]
    base = getattr(sys, "_base_executable", None) or sys.executable
    flags = ["-P"] if sys.version_info >= (3, 11) else []
    return [base if os.path.exists(base) else sys.executable, *flags, "-X", "utf8"]


def run_python(code: str, stdin: str = "", *, trace: bool = True,
               max_events: int = DEFAULT_MAX_EVENTS,
               deadline: float = DEFAULT_DEADLINE,
               interactive: bool = False, seed: int | None = None,
               files: dict[str, str] | None = None, filename: str | None = None) -> dict:
    """Run ``code`` and return the raw result written by the tracer runtime.

    The result always has ``status`` (ok | error | syntax_error | step_limit |
    timeout | crash | needs_input), ``stdout``, ``error`` and - when tracing -
    ``events``.  ``needs_input`` only occurs with ``interactive=True``: the
    program called input() and no line was left for it.
    """
    strict = sandbox_strict()
    payload = {"code": code, "stdin": stdin, "trace": trace, "max_events": max_events,
               "deadline": deadline, "interactive": interactive, "seed": seed, "strict": strict,
               "filename": safe_name(filename or "") or "main.py"}
    env = child_env()
    env.setdefault("MPLBACKEND", "Agg")   # a chart cannot open a window here; it is returned as an image
    with tempfile.TemporaryDirectory(prefix="codelens_") as tmp:
        payload_path = os.path.join(tmp, "payload.json")
        result_path = os.path.join(tmp, "result.json")
        with open(payload_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        if not strict:
            write_files(tmp, files)
        try:
            proc = subprocess.run(
                [*python_command(strict), str(RUNTIME), payload_path, result_path],
                cwd=tmp, env=env, capture_output=True, text=True,
                encoding="utf-8", errors="replace",
                timeout=deadline + 2, creationflags=NO_WINDOW,
            )
            stderr = proc.stderr
        except subprocess.TimeoutExpired:
            stderr = ""
        if os.path.exists(result_path):
            with open(result_path, encoding="utf-8") as fh:
                return json.load(fh)
    if stderr.strip():
        return _empty("crash", {"type": "RuntimeCrash", "line": None, "traceback": [],
                                "message": stderr.strip().splitlines()[-1][:300]})
    return _empty("timeout", None)


def _empty(status: str, error: dict | None) -> dict:
    return {"status": status, "events": [], "final": None, "stdout": "", "error": error,
            "output_truncated": False, "inputs_used": [], "inputs_given": 0, "duration_ms": 0,
            "input_spans": [], "waiting": None}
