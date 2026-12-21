"""Compile-and-run support for the non-Python languages in the language menu.

Python gets the full pipeline (static analysis, tracing, visualization).  C,
C++, Java and JavaScript are compiled / executed with the toolchain found on
this machine, returning output and compiler diagnostics that the agent can
reason about.  Languages whose toolchain is missing are reported as
unavailable instead of failing at run time.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile

from .sandbox import NO_WINDOW, child_env, safe_name, write_files

COMPILE_TIMEOUT = 25
RUN_TIMEOUT = 6
MAX_OUTPUT = 60000

LANGUAGES = {
    "python": {"label": "Python", "ext": "py", "needs": [], "trace": True},
    "c": {"label": "C", "ext": "c", "needs": ["gcc"], "trace": False},
    "cpp": {"label": "C++", "ext": "cpp", "needs": ["g++"], "trace": False},
    "java": {"label": "Java", "ext": "java", "needs": ["javac", "java"], "trace": False},
    "javascript": {"label": "JavaScript", "ext": "js", "needs": ["node"], "trace": False},
}

DIAGNOSTIC = re.compile(
    r"^(?:.*?[\\/])?(?P<file>[\w.\-]+\.(?:c|cpp|java|js)):(?P<line>\d+)(?::(?P<col>\d+))?:?\s*"
    r"(?P<kind>fatal error|error|warning|note)?:?\s*(?P<msg>.*)$")


def available_languages() -> list[dict]:
    """The languages of the menu: can each be run here, and can it be stepped through line by line?"""
    from .trace import tracer_for
    out = []
    for key, spec in LANGUAGES.items():
        missing = [tool for tool in spec["needs"] if shutil.which(tool) is None]
        trace = not missing and tracer_for(key) is not None
        hint = ""
        if missing:
            hint = "Add " + " and ".join(missing) + " to PATH, then restart CodeLens."
        elif not trace and key in ("c", "cpp"):
            hint = "Install GDB with Python support to step through this language."
        elif not trace and key == "java":
            hint = "Use a full JDK with jdk.jdi and jdk.compiler for tracing."
        out.append({"id": key, "label": spec["label"], "available": not missing,
                    "trace": trace, "missing": missing, "hint": hint})
    return out


def _exec(cmd: list[str], cwd: str, stdin: str, timeout: float) -> tuple[str, str, int | None]:
    try:
        proc = subprocess.run(cmd, cwd=cwd, input=stdin, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout,
                              env=child_env(), creationflags=NO_WINDOW)
        return proc.stdout[:MAX_OUTPUT], proc.stderr[:MAX_OUTPUT], proc.returncode
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout if isinstance(exc.stdout, str) else (exc.stdout or b"").decode("utf-8", "replace")
        return out[:MAX_OUTPUT], "", None


def _diagnostics(text: str) -> list[dict]:
    found = []
    for raw in text.splitlines():
        match = DIAGNOSTIC.match(raw.strip())
        if match and match.group("msg"):
            found.append({"line": int(match.group("line")),
                          "column": int(match.group("col")) if match.group("col") else None,
                          "severity": (match.group("kind") or "error").replace("fatal ", ""),
                          "message": match.group("msg").strip()})
    return found


def _result(status: str, stdout: str = "", stderr: str = "", code: int | None = None,
            error: dict | None = None) -> dict:
    return {"status": status, "stdout": stdout, "stderr": stderr, "exit_code": code,
            "diagnostics": _diagnostics(stderr), "error": error}


def run(language: str, source: str, stdin: str = "", files: dict[str, str] | None = None,
        filename: str | None = None) -> dict:
    """Compile (if needed) and run ``source`` together with the other ``files`` of its project.
    Never raises for user errors."""
    spec = LANGUAGES.get(language)
    if spec is None or language == "python":
        return _result("unsupported", error={"type": "Unsupported", "message": f"No runner for {language}."})
    missing = [tool for tool in spec["needs"] if shutil.which(tool) is None]
    if missing:
        return _result("unavailable", error={
            "type": "ToolchainMissing",
            "message": f"{spec['label']} needs {', '.join(missing)} on the PATH of this machine."})

    with tempfile.TemporaryDirectory(prefix="codelens_") as tmp:
        given = safe_name(filename or "") or ""
        if language == "java":
            match = re.search(r"public\s+(?:final\s+)?class\s+(\w+)", source) or \
                re.search(r"class\s+(\w+)", source)
            name = match.group(1) if match else "Main"
        else:
            name = given.rsplit(".", 1)[0] if given.lower().endswith("." + spec["ext"]) else "main"
        main_file = f"{name}.{spec['ext']}"
        # the other files of the project sit next to the program: headers, modules, classes, data
        others = [n for n in write_files(tmp, files) if n.lower() != main_file.lower()]
        path = os.path.join(tmp, main_file)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(source)

        if language == "javascript":
            run_cmd = ["node", path]
        else:
            if language == "java":
                more = [os.path.join(tmp, n) for n in others if n.lower().endswith(".java")]
                compile_cmd = ["javac", "-encoding", "UTF-8", path, *more]
                run_cmd = ["java", "-cp", tmp, name]
            else:
                exe = os.path.join(tmp, "codelens_prog.exe" if os.name == "nt" else "codelens_prog")
                compiler = "gcc" if language == "c" else "g++"
                flags = ["-std=gnu11"] if language == "c" else ["-std=gnu++17"]
                units = (".c",) if language == "c" else (".cpp", ".cc", ".cxx")
                more = [os.path.join(tmp, n) for n in others if n.lower().endswith(units)]
                compile_cmd = [compiler, *flags, "-Wall", path, *more, "-lm", "-o", exe]
                run_cmd = [exe]
            out, err, code = _exec(compile_cmd, tmp, "", COMPILE_TIMEOUT)
            if code is None:
                return _result("timeout", error={"type": "Timeout", "message": "Compilation took too long."})
            if code != 0:
                diags = _diagnostics(err)
                first = next((d for d in diags if d["severity"] == "error"), None)
                return _result("compile_error", out, err, code, {
                    "type": "CompileError", "line": first["line"] if first else None,
                    "message": first["message"] if first else err.strip().splitlines()[-1][:300]})

        out, err, code = _exec(run_cmd, tmp, stdin, RUN_TIMEOUT)
        if code is None:
            return _result("timeout", out, err, None, {
                "type": "Timeout", "message": "The program ran for too long (possible infinite loop)."})
        if code != 0:
            return _result("error", out, err, code, _runtime_error(err, code, name, spec["ext"]))
        return _result("ok", out, err, code)


def _runtime_error(stderr: str, code: int, name: str, ext: str) -> dict:
    """Pick the line that names the error out of a Node / Java stack trace."""
    lines = [ln.strip() for ln in stderr.splitlines() if ln.strip()]
    named = next((ln for ln in lines if re.match(r"^(Exception in thread|Caused by:|\w*(Error|Exception)\b)", ln)), None)
    message = named or (lines[-1] if lines else f"The program ended with exit code {code}.")
    kind = re.search(r"([A-Za-z.]*(?:Error|Exception))", message)
    where = re.search(rf"{re.escape(name)}\.{ext}:(\d+)", stderr)
    return {"type": kind.group(1).split(".")[-1] if kind else "RuntimeError",
            "line": int(where.group(1)) if where else None, "message": message[:300]}
