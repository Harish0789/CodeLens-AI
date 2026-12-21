"""Turns raw tracer events into learner-facing execution steps.

A *step* answers "which line just ran, and what does the program state look
like afterwards?".  Each step carries the call stack with variables, the list
of variables that changed, how much output exists so far and a short
plain-language note describing what happened - all derived from the real run.
"""
from __future__ import annotations

import ast
import inspect
import re
import shutil

from ..analyzer.source import SourceIndex, assigned_names, try_index
from . import calc, generic
from .errors import LIMIT_KNOWLEDGE, enrich
from .sandbox import DEFAULT_DEADLINE, DEFAULT_MAX_EVENTS, run_python

MAX_STACK_SHOWN = 12
_ES_MODULE = re.compile(r"^\s*(?:import\s+[\w{*'\"]|export\s+(?:default|const|let|var|function|class|\{))", re.M)


# --------------------------------------------------------------------- build
def trace_program(code: str, stdin: str = "", *, max_events: int = DEFAULT_MAX_EVENTS,
                  deadline: float = DEFAULT_DEADLINE, interactive: bool = False,
                  seed: int | None = None, files: dict[str, str] | None = None,
                  filename: str | None = None) -> dict:
    """Execute ``code`` with tracing and return the processed trace.

    With ``interactive`` the trace may end with status ``needs_input``: the
    program is waiting at an input() call for a line that was not supplied.
    """
    raw = run_python(code, stdin, trace=True, max_events=max_events, deadline=deadline,
                     interactive=interactive, seed=seed, files=files, filename=filename)
    return build_trace(raw, code)


def _fitted(function):
    """Call a tracer with the options it understands (not every tracer takes project files, for example)."""
    accepted = set(inspect.signature(function).parameters)

    def run(code: str, stdin: str = "", **options):
        return function(code, stdin, **{k: v for k, v in options.items() if k in accepted})
    return run


def tracer_for(language: str):
    """The function that traces ``language`` on this computer, or None when its tools are missing."""
    if language == "python":
        return trace_program
    try:
        if language in ("c", "cpp"):
            from . import c_trace
            if c_trace.can_trace(language):
                return lambda code, stdin="", **kw: c_trace.trace_c(code, stdin, language=language, **kw)
        elif language == "java":
            from . import java_trace
            ready = getattr(java_trace, "can_trace", None)
            if ready() if ready else bool(shutil.which("javac") and shutil.which("java")):
                return _fitted(java_trace.trace_java)
        elif language == "javascript":
            from . import js_trace
            ready = getattr(js_trace, "can_trace", None)
            if ready() if ready else bool(shutil.which("node")):
                return _fitted(js_trace.trace_js)
    except ImportError:
        return None
    return None


def trace_any(language: str, code: str, stdin: str = "", *, interactive: bool = False,
              seed: int | None = None, files: dict[str, str] | None = None,
              filename: str | None = None, max_events: int = DEFAULT_MAX_EVENTS) -> dict | None:
    """Trace a program written in any language CodeLens can step through (None: this one cannot be)."""
    if language == "python":
        return trace_program(code, stdin, interactive=interactive, seed=seed, files=files,
                             filename=filename, max_events=max_events)
    run = tracer_for(language)
    if run is None:
        return None
    if language == "javascript" and _ES_MODULE.search(code):
        return None       # the debugger runs classic scripts; a module with import / export is run plainly
    raw = run(code, stdin, interactive=interactive, files=files, filename=filename, max_events=max_events)
    if raw.get("status") == "unavailable":
        return None
    return build_trace(echo_input(raw), code, language)


def echo_input(raw: dict) -> dict:
    """Write each line the program read into its output at the place where it was read.

    A terminal shows what is typed; a program fed from a file does not.  Tracers that only count the
    lines read (``inp`` on every event) get the same console as the others: `How many? 3`.
    """
    used = raw.get("inputs_used") or []
    events = raw.get("events") or []
    if not used or raw.get("input_spans") or not events:
        return raw
    text = raw.get("stdout", "")
    pieces, spans = [], []
    position = shift = read = 0
    for event in events:
        at = min(max(event.get("out", 0), position), len(text))
        while read < min(event.get("inp", 0), len(used)):
            pieces.append(text[position:at])
            position = at
            spans.append([at + shift, at + shift + len(used[read])])
            pieces.append(used[read] + "\n")
            shift += len(used[read]) + 1
            read += 1
        event["out"] = at + shift
    while read < len(used):          # read by the very last line, after the last event
        pieces.append(text[position:])
        position = len(text)
        spans.append([len(text) + shift, len(text) + shift + len(used[read])])
        pieces.append(used[read] + "\n")
        shift += len(used[read]) + 1
        read += 1
    pieces.append(text[position:])
    final = raw.get("final")
    if final is not None and "out" in final:
        final = {**final, "out": len(text) + shift}
    waiting = raw.get("waiting")
    out = "".join(pieces)
    if waiting is not None:
        waiting = {**waiting, "prompt": out.rsplit("\n", 1)[-1]}
    return {**raw, "stdout": out, "input_spans": spans, "final": final, "waiting": waiting}


def quick_run(code: str, stdin: str = "", *, deadline: float = 4.0, seed: int | None = None,
              files: dict[str, str] | None = None) -> dict:
    """Execute without tracing (fast) - used to test candidate patches."""
    raw = run_python(code, stdin, trace=False, deadline=deadline, seed=seed, files=files)
    return {"status": raw["status"], "stdout": raw["stdout"], "error": enrich(raw.get("error")),
            "duration_ms": raw.get("duration_ms", 0)}


def measure(code: str, stdin: str = "", *, deadline: float = 5.0, seed: int | None = None,
            files: dict[str, str] | None = None) -> dict:
    """Run to completion and count the work done: lines executed and function calls made.

    Unlike a trace this is not cut off after 1500 steps, so two versions of a program can be
    compared on their whole run.
    """
    raw = run_python(code, stdin, trace="count", deadline=deadline, seed=seed, files=files)
    work = raw.get("work") or {}
    return {"status": raw["status"], "stdout": raw["stdout"], "error": enrich(raw.get("error")),
            "lines": work.get("lines", 0), "calls": work.get("calls", 0),
            "duration_ms": raw.get("duration_ms", 0)}


def build_trace(raw: dict, source: str, language: str = "python") -> dict:
    events = raw.get("events") or []
    states, final_state = _fill_states(events, raw.get("final"))
    steps = _build_steps(events, states, final_state)
    index = try_index(source) if language == "python" else None
    stdout = raw.get("stdout", "")
    status = raw["status"]
    _diff_steps(steps, states[0] if states else None)
    if language == "java":
        # the JVM starting main() and taking control back are not lines of the learner's program
        steps = [s for s in steps if s["fid"] != 0]
        for number, step in enumerate(steps):
            step["i"] = number
    if index is not None:
        _annotate(steps, index, stdout, raw.get("inputs_used", []),
                  complete=status in ("ok", "error"))
    elif language != "python":
        generic.annotate(steps, source, language, stdout, raw.get("inputs_used", []),
                         complete=status in ("ok", "error"))
    for step in steps:
        step.pop("_env", None)

    error = enrich(raw.get("error"))
    if status in LIMIT_KNOWLEDGE:
        info = LIMIT_KNOWLEDGE[status]
        last_line = steps[-1]["line"] if steps else None
        error = {"type": "InfiniteLoop" if status == "step_limit" else "Timeout",
                 "message": info["meaning"], "line": last_line, "traceback": [],
                 "category": info["category"], "friendly": info["meaning"],
                 "common_causes": info["causes"], "concept": info["concept"]}

    line_counts: dict[int, int] = {}
    for step in steps:
        if step["event"] != "resume":
            line_counts[step["line"]] = line_counts.get(step["line"], 0) + 1
    module_locals = final_state["frames"][0]["locals"] if final_state["frames"] else {}
    if language in ("c", "cpp", "java"):
        # these programs live in main(): what it holds at the end is what the program built
        entry = next((f for f in final_state["frames"][1:2]), None)
        if entry is None:      # main has already returned: take what it held when it was last seen
            entry = next((f for s in reversed(steps) for f in s["stack"] if f.get("id") == 1 and "locals" in f), None)
        if entry is not None:
            module_locals = {**module_locals, **{k: v for k, v in entry.get("locals", {}).items() if k != "args"}}
    waiting = raw.get("waiting")
    if waiting:
        waiting = {**waiting, "line": steps[-1]["line"] if steps else None}
    return {
        "status": status,
        "stdout": stdout,
        "error": error,
        "steps": steps,
        "waiting": waiting,
        "input_spans": raw.get("input_spans", []),
        "images": raw.get("images") or [],
        "truncated": status in ("step_limit", "timeout"),
        "output_truncated": raw.get("output_truncated", False),
        "inputs_used": raw.get("inputs_used", []),
        "inputs_given": raw.get("inputs_given", 0),
        "stderr": raw.get("stderr", ""),
        "diagnostics": raw.get("diagnostics") or [],
        "final_vars": {k: v for k, v in module_locals.items()
                       if v.get("t") not in ("function", "class", "module")},
        "stats": {
            "steps": len(steps),
            "events": len(events),
            "max_depth": max((s["depth"] for s in steps), default=0),
            "duration_ms": raw.get("duration_ms", 0),
            "line_counts": line_counts,
        },
    }


def _fill_states(events: list[dict], final: dict | None) -> tuple[list[dict], dict]:
    """Give every snapshot complete frames (deep stacks omit unchanged locals)."""
    cache: dict[int, dict] = {}

    def fill(snapshot: dict) -> dict:
        frames = []
        for fr in snapshot["frames"]:
            if "locals" in fr:
                cache[fr["id"]] = fr["locals"]
            frames.append({"id": fr["id"], "func": fr["func"], "line": fr["line"],
                           "locals": cache.get(fr["id"], {})})
        return {"frames": frames, "out": snapshot["out"], "inp": snapshot.get("inp", 0)}

    states = [fill(ev) for ev in events]
    if final is not None:
        final_state = fill(final)
    elif states:
        final_state = states[-1]
    else:
        final_state = {"frames": [], "out": 0, "inp": 0}
    return states, final_state


def _build_steps(events: list[dict], states: list[dict], final_state: dict) -> list[dict]:
    steps: list[dict] = []
    n = len(events)

    def state(k: int) -> dict:
        return states[k] if k < n else final_state

    def emit(event: str, line: int, func: str, fid: int, k: int, **extra) -> None:
        st = state(k)
        stack = st["frames"]
        if len(stack) > MAX_STACK_SHOWN:  # very deep recursion: keep both ends
            hidden = len(stack) - MAX_STACK_SHOWN + 1
            stack = stack[:2] + [{"elided": hidden}] + stack[2 + hidden:]
        steps.append({"i": len(steps), "event": event, "line": line, "func": func, "fid": fid,
                      "depth": max(len(st["frames"]) - 1, 0), "stack": stack,
                      "out": st["out"], "inp": st["inp"], **extra})

    def calls(k: int) -> dict:
        return {"calls": events[k]["func"]} if k < n and events[k]["ev"] == "call" else {}

    i = 0
    while i < n:
        ev = events[i]
        kind = ev["ev"]
        returned = None
        if kind in ("call", "unwind") or (kind == "exception" and not ev.get("first")):
            i += 1
            continue
        if kind == "line":
            nxt = events[i + 1] if i + 1 < n else None
            same_frame = nxt is not None and nxt["fid"] == ev["fid"]
            if same_frame and nxt["ev"] == "return":
                emit("return", ev["line"], ev["func"], ev["fid"], i + 1, ret=nxt.get("ret"))
                returned = nxt
                i += 2
            elif same_frame and nxt["ev"] == "exception" and nxt.get("first"):
                emit("exception", ev["line"], ev["func"], ev["fid"], i + 1, exc=nxt["exc"])
                i += 2
            else:
                emit("line", ev["line"], ev["func"], ev["fid"], i + 1, **calls(i + 1))
                i += 1
        elif kind == "return":
            emit("return", ev["line"], ev["func"], ev["fid"], i, ret=ev.get("ret"))
            returned = ev
            i += 1
        else:  # first sighting of an exception
            emit("exception", ev["line"], ev["func"], ev["fid"], i, exc=ev["exc"])
            i += 1

        if returned is not None and len(returned["frames"]) >= 2:
            # Control goes back to the caller, whose line now finishes executing.
            caller = returned["frames"][-2]
            nxt = events[i] if i < n else None
            if nxt is not None and nxt["fid"] == caller["id"] and nxt["ev"] == "return":
                continue  # the caller returns straight away: shown as its own step
            if (nxt is not None and nxt["fid"] == caller["id"] and nxt["ev"] == "exception"
                    and nxt.get("first")):
                emit("exception", caller["line"], caller["func"], caller["id"], i, exc=nxt["exc"])
                i += 1
                continue
            emit("resume", caller["line"], caller["func"], caller["id"], i, **calls(i))
    return steps


def _sig(value: dict):
    """Structural signature of a serialised value, ignoring object identities."""
    if "items" in value:
        return (value["t"], tuple(_sig(x) for x in value["items"]), value.get("len"))
    if "entries" in value:
        return (value["t"], tuple((_sig(k), _sig(v)) for k, v in value["entries"]), value.get("len"))
    if "attrs" in value:
        return (value.get("cls"), tuple((k, _sig(v)) for k, v in value["attrs"].items()))
    return (value.get("t"), value.get("r"))


def _diff_steps(steps: list[dict], initial: dict | None = None) -> None:
    """Record, per step, which variables were created, updated or deleted.

    ``initial`` is the state before the first line ran: what is already there (the globals of a C
    program, the empty frame of its main) is where the program starts, not something a line created.
    """
    known: dict[int, dict] = {0: {}}  # last seen variables of every frame
    for frame in (initial or {}).get("frames", []):
        known[frame["id"]] = frame.get("locals", {})
    for step in steps:
        changes = []
        # variables visible to the line *before* it ran: globals, then the frame's own
        step["_env"] = {**known.get(0, {}), **known.get(step["fid"], {})}
        for frame in step["stack"]:
            if "elided" in frame:
                continue
            fid, local_vars = frame["id"], frame["locals"]
            before = known.get(fid)
            for name, value in local_vars.items():
                if before is None:
                    kind = "param"
                elif name not in before:
                    kind = "new"
                elif before[name] is value or before[name] == value or _sig(before[name]) == _sig(value):
                    continue
                else:
                    kind = "upd"
                changes.append({"fid": fid, "func": frame["func"], "name": name, "kind": kind,
                                "before": before[name]["r"] if kind == "upd" else None,
                                "after": value["r"], "type": value["t"]})
            if before is not None:
                for name in before:
                    if name not in local_vars:
                        changes.append({"fid": fid, "func": frame["func"], "name": name,
                                        "kind": "del", "before": before[name]["r"],
                                        "after": None, "type": before[name]["t"]})
            known[fid] = local_vars
        step["changes"] = changes


# ------------------------------------------------------------------ annotate
def _annotate(steps: list[dict], index: SourceIndex, stdout: str, inputs: list[str],
              complete: bool) -> None:
    """Add branch decisions, loop iteration numbers and plain-language notes."""
    last_seen: dict[int, int] = {}
    next_same = [-1] * len(steps)
    for k in range(len(steps) - 1, -1, -1):
        next_same[k] = last_seen.get(steps[k]["fid"], -1)
        last_seen[steps[k]["fid"]] = k

    iterations: dict[tuple[int, int], int] = {}
    prev_out = prev_inp = 0
    for k, step in enumerate(steps):
        stmt = index.stmt_at.get(step["line"])
        if step["event"] == "return" and isinstance(stmt, (ast.If, ast.While, ast.For)) and stmt.body \
                and stmt.body[0].lineno != step["line"]:
            step["branch"] = False  # the test failed and nothing follows it: the function ends here
        elif step["event"] == "line" and isinstance(stmt, (ast.If, ast.While, ast.For)) and stmt.body:
            body_line = stmt.body[0].lineno
            if body_line != step["line"]:
                j = next_same[k]
                while j != -1 and steps[j]["event"] == "resume" and steps[j]["line"] == step["line"]:
                    j = next_same[j]
                taken = j != -1 and steps[j]["line"] == body_line
                if j != -1 or complete:  # a cut-off trace cannot tell what came next
                    step["branch"] = taken
                if isinstance(stmt, (ast.While, ast.For)) and taken:
                    key = (step["fid"], step["line"])
                    iterations[key] = iterations.get(key, 0) + 1
                    step["iter"] = iterations[key]
        read = inputs[prev_inp:step["inp"]]
        step["note"] = _note(step, stmt, index, stdout[prev_out:step["out"]], read)
        if step["event"] == "resume" and not step.get("calls"):
            worked = calc.describe_resume(step, stmt, focus_locals(step))
        else:
            worked = calc.describe(step, stmt, step.get("_env", {}), focus_locals(step))
        if worked:
            step["calc"] = worked
        prev_out, prev_inp = step["out"], step["inp"]


def _frame(step: dict, fid: int) -> dict | None:
    return next((f for f in step["stack"] if f.get("id") == fid), None)


def _phrase_changes(step: dict) -> list[str]:
    phrases = []
    for ch in step["changes"]:
        if ch["kind"] == "param":
            continue
        if ch["type"] in ("function", "class", "module") and ch["kind"] == "new":
            continue
        if ch["kind"] == "new":
            phrases.append(f"`{ch['name']}` is created with the value {ch['after']}")
        elif ch["kind"] == "upd":
            phrases.append(f"`{ch['name']}` changes from {ch['before']} to {ch['after']}")
        else:
            phrases.append(f"`{ch['name']}` is deleted")
    return phrases


def _sentence(parts: list[str]) -> str:
    text = "; ".join(parts)
    return text[0].upper() + text[1:] + "."


def _call_phrase(step: dict) -> str:
    top = step["stack"][-1] if step["stack"] else {}
    args = ", ".join(f"{k}={v['r']}" for k, v in top.get("locals", {}).items())
    return f"Calls `{step['calls']}({args})` - a new frame is pushed onto the call stack."


def _printed(text: str) -> str:
    shown = text.rstrip("\n")
    if len(shown) > 120:
        shown = shown[:119] + "…"
    return shown


def _note(step: dict, stmt: ast.stmt | None, index: SourceIndex, printed: str,
          read: list[str]) -> str:
    """One or two plain sentences: what this step did, using the real values."""
    event = step["event"]
    if event == "exception":
        exc = step["exc"]
        return f"Raises {exc['type']}: {exc['msg']}"
    if event == "resume":
        parts = _phrase_changes(step)
        text = f"Back in `{step['func']}`, line {step['line']} finishes"
        text += (": " + "; ".join(parts) + ".") if parts else "."
        if printed:
            text += f" Prints: {_printed(printed)}"
        if step.get("calls"):
            text += " " + _call_phrase(step)
        return text
    if event == "return":
        ret = (step.get("ret") or {"r": "None"})["r"]
        tail = f"`{step['func']}` returns {ret} and its frame is removed from the call stack."
        if isinstance(stmt, ast.Return) or stmt is None:
            return tail
        return _line_note(step, stmt, index, printed, read) + " Then " + tail
    return _line_note(step, stmt, index, printed, read)


def _line_note(step: dict, stmt: ast.stmt | None, index: SourceIndex, printed: str,
               read: list[str]) -> str:
    if step.get("calls"):
        return _call_phrase(step)
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
        params = ", ".join(a.arg for a in stmt.args.args)
        return f"Defines the function `{stmt.name}({params})`. Its body runs only when it is called."
    if isinstance(stmt, ast.ClassDef):
        return f"Defines the class `{stmt.name}`."
    if isinstance(stmt, (ast.Import, ast.ImportFrom)):
        return "Imports " + ", ".join(f"`{a.asname or a.name}`" for a in stmt.names) + "."
    if isinstance(stmt, (ast.For, ast.While, ast.If)) and "branch" not in step:
        what = "loop" if isinstance(stmt, (ast.For, ast.While)) else "condition"
        return f"Evaluates the {what} header again (the trace was cut off here)."
    if isinstance(stmt, ast.For):
        if step["branch"]:
            target = index.segment(stmt.target)
            frame = _frame(step, step["fid"]) or {}
            values = [frame["locals"][n]["r"] for n in assigned_names(stmt)
                      if n in frame.get("locals", {})]
            shown = f"`{target}` = {', '.join(values)}" if values else f"`{target}` takes the next item"
            return f"Loop iteration {step.get('iter', '?')}: {shown}."
        return "The `for` loop has no more items, so the loop ends."
    if isinstance(stmt, ast.While):
        test = index.segment(stmt.test)
        if step["branch"]:
            return f"Condition `{test}` is True, so the loop body runs (iteration {step.get('iter', '?')})."
        return f"Condition `{test}` is False, so the loop ends."
    if isinstance(stmt, ast.If):
        test = index.segment(stmt.test)
        if step["branch"]:
            return f"Condition `{test}` is True, so the indented block runs."
        if not stmt.orelse:
            return f"Condition `{test}` is False, so the block is skipped."
        is_elif = len(stmt.orelse) == 1 and isinstance(stmt.orelse[0], ast.If)
        return f"Condition `{test}` is False, so " + (
            "the next `elif` is checked." if is_elif else "the `else` branch runs.")
    if isinstance(stmt, ast.Break):
        return "`break` leaves the loop immediately."
    if isinstance(stmt, ast.Continue):
        return "`continue` skips the rest of the body and starts the next iteration."
    if isinstance(stmt, ast.Pass):
        return "`pass` does nothing."
    if isinstance(stmt, ast.Try):
        return "Enters the `try` block."
    if stmt is None and index.line_text(step["line"]).lstrip().startswith("except"):
        return "The error is caught by this `except` clause, so the program keeps running."

    changes = _phrase_changes(step)
    prefix = ""
    if read:
        prefix = "Reads the input " + ", ".join(f"`{r}`" for r in read) + ". "
        printed = ""  # the echoed prompt is not program output worth narrating
    is_print = (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)
                and isinstance(stmt.value.func, ast.Name) and stmt.value.func.id == "print")
    if is_print:
        return prefix + (f"Prints: {_printed(printed)}" if printed.strip() else "Prints an empty line.")
    if changes:
        text = _sentence(changes)
    elif isinstance(stmt, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
        frame = _frame(step, step["fid"]) or {}
        kept = [f"`{n}` keeps the value {frame['locals'][n]['r']}" for n in assigned_names(stmt)
                if n in frame.get("locals", {})]
        text = (_sentence(kept)[:-1] + " (assigned again, same value).") if kept else "Updates a value in place."
    else:
        text = "Executes this line."
    if printed:
        text += f" Prints: {_printed(printed)}"
    return prefix + text


# ------------------------------------------------------------------- queries
def focus_locals(step: dict) -> dict:
    """Variables of the frame the step executed in."""
    frame = _frame(step, step["fid"]) or (step["stack"][-1] if step["stack"] else {})
    return frame.get("locals", {})


def variable_history(trace: dict, name: str) -> list[dict]:
    """Every step at which ``name`` was created or changed."""
    history = []
    for step in trace["steps"]:
        for ch in step["changes"]:
            if ch["name"] == name and ch["kind"] != "del":
                history.append({"step": step["i"], "line": step["line"], "func": ch["func"],
                                "value": ch["after"], "before": ch["before"], "kind": ch["kind"],
                                "calc": step.get("calc")})
    return history


def loop_summary(trace: dict) -> list[dict]:
    """Iteration count per loop line, from the real run."""
    counts: dict[int, int] = {}
    for step in trace["steps"]:
        if "iter" in step:
            counts[step["line"]] = counts.get(step["line"], 0) + 1
    return [{"line": line, "iterations": n} for line, n in sorted(counts.items())]


def render_steps(trace: dict, start: int = 0, end: int | None = None,
                 source_lines: list[str] | None = None) -> str:
    """Compact text rendering of a step range (for agent observations)."""
    rows = []
    for step in trace["steps"][start:end]:
        code = ""
        if source_lines and 0 < step["line"] <= len(source_lines):
            code = source_lines[step["line"] - 1].strip()
        where = "" if step["func"] == "<module>" else f" [{step['func']}]"
        rows.append(f"#{step['i']} L{step['line']}{where} {code}  =>  {step.get('note', step['event'])}")
    return "\n".join(rows)
