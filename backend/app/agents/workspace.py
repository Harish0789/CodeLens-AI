"""The agent's environment: a workspace (memory) plus the tools that act on it.

Every brain - rule-based, Claude or a local LLM - perceives and acts only
through these tools, so whatever the agent claims about the program's
behaviour comes from a real analysis or a real execution.
"""
from __future__ import annotations

import difflib
from dataclasses import dataclass, field
from typing import Callable

from ..analyzer.static import analyze
from ..execution import runners
from ..execution.trace import (focus_locals, loop_summary, measure, quick_run, render_steps,
                               trace_program, variable_history)

MAX_TEXT = 1800


def clip(text: str, limit: int = MAX_TEXT) -> str:
    return text if len(text) <= limit else text[:limit] + f"\n… ({len(text) - limit} more characters)"


def normalise_output(text: str) -> str:
    return "\n".join(line.rstrip() for line in text.strip().splitlines())


def unified_diff(before: str, after: str) -> list[dict]:
    """Line diff as [{"op": " " | "+" | "-", "text": str, "old": n, "new": n}]."""
    a, b = before.splitlines(), after.splitlines()
    rows: list[dict] = []
    matcher = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                rows.append({"op": " ", "text": a[i1 + k], "old": i1 + k + 1, "new": j1 + k + 1})
            continue
        for k in range(i1, i2):
            rows.append({"op": "-", "text": a[k], "old": k + 1, "new": None})
        for k in range(j1, j2):
            rows.append({"op": "+", "text": b[k], "old": None, "new": k + 1})
    return rows


@dataclass
class Workspace:
    """Blackboard shared by the agents during one run."""
    code: str
    stdin: str = ""
    language: str = "python"
    expected_output: str | None = None
    seed: int | None = None            # fixes `random` so every run in a session sees the same numbers
    files: dict | None = None          # the other files of the learner's project: name -> text
    analysis: dict | None = None       # of the learner's program
    trace: dict | None = None
    last_analysis: dict | None = None  # of whatever program a tool looked at last
    last_trace: dict | None = None
    fix: dict | None = None            # best candidate fix so far
    speedup: dict | None = None        # best verified faster version so far
    baseline: dict | None = None       # measured work of the learner's program (lines, calls, output)
    whatif: dict | None = None
    tool_calls: int = 0
    executions: int = 0
    log: list[str] = field(default_factory=list)  # short memory of observations

    @property
    def is_python(self) -> bool:
        return self.language == "python"

    def remember(self, note: str) -> None:
        self.log.append(note)


# ------------------------------------------------------------------- tools
def _var_table(local_vars: dict, limit: int = 24) -> dict:
    return {k: v["r"] for k, v in list(local_vars.items())[:limit]
            if v.get("t") not in ("function", "class", "module")}


def summarise_analysis(analysis: dict) -> dict:
    data: dict = {"parses": analysis["ok"]}
    if not analysis["ok"]:
        err = analysis["syntax_error"]
        data["syntax_error"] = {"type": err["type"], "line": err["line"], "message": err["message"],
                                "kind": err["kind"], "text": err.get("text", ""), "hint": err["hint"]}
        return data
    data["issues"] = [{"severity": i["severity"], "code": i["code"], "line": i["line"],
                       "message": i["message"], "hint": i["hint"]} for i in analysis["issues"][:12]]
    data["complexity"] = {"time": analysis["complexity"]["time"], "space": analysis["complexity"]["space"],
                          "why": analysis["complexity"]["time_reasons"][:3]}
    if analysis.get("optimizations"):
        data["optimizations"] = [{"line": o["line"], "what": o["title"], "change": o["change"],
                                  "cost_now": o["now"], "cost_after": o["better"]}
                                 for o in analysis["optimizations"][:6]]
    if analysis.get("algorithm"):
        data["algorithm"] = analysis["algorithm"]["name"]
    st = analysis["structure"]
    data["structure"] = {
        "functions": [f"{f['name']}({', '.join(f['params'])})" + (" [recursive]" if f["recursive"] else "")
                      for f in st["functions"]],
        "loops": [f"line {lp['line']}: {lp['header']}" for lp in st["loops"]],
        "branches": st["branches"]}
    data["metrics"] = {k: analysis["metrics"][k] for k in ("code_lines", "cyclomatic", "max_nesting")}
    return data


def summarise_trace(trace: dict, source: str) -> dict:
    lines = source.splitlines()
    steps = trace["steps"]
    data: dict = {"status": trace["status"], "steps": len(steps),
                  "stdout": clip(trace["stdout"], 1200),
                  "inputs_read": trace["inputs_used"],
                  "final_variables": _var_table(trace["final_vars"])}
    if trace["error"]:
        err = trace["error"]
        data["error"] = {"type": err["type"], "message": err["message"], "line": err.get("line"),
                         "code": lines[err["line"] - 1].strip() if err.get("line") and err["line"] <= len(lines) else "",
                         "traceback": err.get("traceback", [])[-4:]}
        if steps:
            data["variables_at_failure"] = _var_table(focus_locals(steps[-1]))
    loops = loop_summary(trace)
    if loops:
        data["loop_iterations"] = loops
    if steps:
        tail = 14 if trace["error"] else 8
        data["last_steps"] = render_steps(trace, max(0, len(steps) - tail), None, lines)
        if len(steps) > tail:
            data["first_steps"] = render_steps(trace, 0, min(6, len(steps) - tail), lines)
    return data


def tool_analyze_code(ws: Workspace, code: str | None = None) -> tuple[str, dict]:
    target = code if code else ws.code
    if not ws.is_python:
        return "Static analysis is available for Python only.", {"available": False}
    analysis = analyze(target)
    ws.last_analysis = analysis
    if not code:
        ws.analysis = analysis
    data = summarise_analysis(analysis)
    if not analysis["ok"]:
        err = analysis["syntax_error"]
        return f"Syntax error on line {err['line']}: {err['message']}", data
    counts = analysis["quality"]["counts"]
    return (f"Parsed OK - {counts['error']} error(s), {counts['warning']} warning(s); "
            f"time {analysis['complexity']['time']}, space {analysis['complexity']['space']}"), data


def tool_run_program(ws: Workspace, code: str | None = None, stdin: str | None = None) -> tuple[str, dict]:
    target = code if code else ws.code
    given = ws.stdin if stdin is None else stdin
    ws.executions += 1
    if not ws.is_python:
        result = runners.run(ws.language, target, given, ws.files)
        data = {"status": result["status"], "stdout": clip(result["stdout"], 1200),
                "stderr": clip(result["stderr"], 1200), "diagnostics": result["diagnostics"][:8]}
        if not code:
            ws.trace = {"status": result["status"], "stdout": result["stdout"], "steps": [],
                        "error": result.get("error"), "raw": result}
        return f"{ws.language} run finished with status {result['status']}", data
    trace = trace_program(target, given, seed=ws.seed, files=ws.files)
    ws.last_trace = trace
    if not code and stdin is None:
        ws.trace = trace
    data = summarise_trace(trace, target)
    if trace["error"]:
        err = trace["error"]
        where = f" on line {err['line']}" if err.get("line") else ""
        return f"{err['type']}{where}: {err['message']}"[:200], data
    return f"Ran to completion in {len(trace['steps'])} steps; printed {len(trace['stdout'])} characters", data


def tool_inspect_steps(ws: Workspace, start: int, end: int) -> tuple[str, dict]:
    if not ws.trace or not ws.trace.get("steps"):
        return "No trace yet - call run_program first.", {"tool_error": "no trace available"}
    steps = ws.trace["steps"]
    start = max(0, min(int(start), len(steps) - 1))
    end = max(start + 1, min(int(end), start + 40, len(steps)))
    lines = ws.code.splitlines()
    rows = []
    for step in steps[start:end]:
        rows.append({"step": step["i"], "line": step["line"], "function": step["func"],
                     "code": lines[step["line"] - 1].strip() if step["line"] <= len(lines) else "",
                     "what_happened": step.get("note", ""),
                     "variables": _var_table(focus_locals(step), 14)})
    return f"Steps {start}–{end - 1} of {len(steps)}", {"steps": rows, "total_steps": len(steps)}


def tool_variable_history(ws: Workspace, name: str) -> tuple[str, dict]:
    if not ws.trace or not ws.trace.get("steps"):
        return "No trace yet - call run_program first.", {"tool_error": "no trace available"}
    history = variable_history(ws.trace, name)
    if not history:
        return f"`{name}` never received a value during the run.", {"name": name, "changes": []}
    values = " → ".join(h["value"] for h in history[:14])
    return f"`{name}` changed {len(history)} time(s): {values}"[:240], {"name": name, "changes": history[:60]}


def judge(result: dict, expected: str | None) -> tuple[bool, str]:
    """Goal test for a candidate program."""
    if result["status"] != "ok":
        err = result.get("error") or {}
        return False, f"still fails: {err.get('type', result['status'])}"
    if expected is not None and normalise_output(result["stdout"]) != normalise_output(expected):
        return False, "runs, but the output does not match the expected output"
    return True, "runs to completion" + (" and matches the expected output" if expected is not None else "")


def tool_test_fix(ws: Workspace, code: str, explanation: str = "") -> tuple[str, dict]:
    """Execute a candidate fix and record it if it passes the goal test."""
    ws.executions += 1
    if not ws.is_python:
        result = runners.run(ws.language, code, ws.stdin, ws.files)
        result = {"status": "ok" if result["status"] == "ok" else "error", "stdout": result["stdout"],
                  "error": result.get("error")}
    else:
        result = quick_run(code, ws.stdin, seed=ws.seed, files=ws.files)
    passed, verdict = judge(result, ws.expected_output)
    data = {"passed": passed, "verdict": verdict, "status": result["status"],
            "stdout": clip(result["stdout"], 1000)}
    if result.get("error"):
        err = result["error"]
        data["error"] = {"type": err.get("type"), "message": err.get("message"), "line": err.get("line")}
    candidate = {"code": code, "explanation": explanation, "verified": passed, "verdict": verdict,
                 "output": result["stdout"], "diff": unified_diff(ws.code, code),
                 "error": data.get("error")}
    if passed or ws.fix is None or not ws.fix["verified"]:
        ws.fix = candidate
    return ("PASS - " if passed else "FAIL - ") + verdict, data


def tool_test_speedup(ws: Workspace, code: str, explanation: str = "") -> tuple[str, dict]:
    """Goal test for an optimisation: same output as the original, and no more work than before."""
    if not ws.is_python:
        return "Measuring work is available for Python only.", {"tool_error": "python only"}
    if ws.baseline is None:
        ws.executions += 1
        ws.baseline = measure(ws.code, ws.stdin, seed=ws.seed, files=ws.files)
        ws.baseline["estimate"] = (analyze(ws.code).get("complexity") or {})
    base = ws.baseline
    ws.executions += 1
    cand = measure(code, ws.stdin, seed=ws.seed, files=ws.files)
    estimate = analyze(code).get("complexity") or {}
    data: dict = {"original": {"status": base["status"], "lines_executed": base["lines"], "calls": base["calls"],
                               "estimated_time": base["estimate"].get("time")},
                  "candidate": {"status": cand["status"], "lines_executed": cand["lines"], "calls": cand["calls"],
                                "estimated_time": estimate.get("time")}}
    if cand["status"] != "ok":
        err = cand.get("error") or {}
        verdict = f"the rewritten program fails: {err.get('type', cand['status'])}"
        data["candidate"]["error"] = {"type": err.get("type"), "message": err.get("message"), "line": err.get("line")}
        passed = False
    elif base["status"] != "ok":
        verdict = ("the original did not finish in the sandbox, so the outputs cannot be compared; "
                   "the rewritten version finishes")
        data["candidate"]["stdout"] = clip(cand["stdout"], 600)
        passed = False
    elif cand["stdout"] != base["stdout"]:
        verdict = "the output changed, so this is not the same program any more"
        data["original"]["stdout"] = clip(base["stdout"], 500)
        data["candidate"]["stdout"] = clip(cand["stdout"], 500)
        passed = False
    elif ws.expected_output is not None and normalise_output(cand["stdout"]) != normalise_output(ws.expected_output):
        verdict = "the output does not match the expected output"
        passed = False
    elif cand["lines"] > base["lines"] * 1.1 + 6:
        verdict = (f"same output, but it does more work than before "
                   f"({cand['lines']} lines executed instead of {base['lines']})")
        passed = False
    else:
        saved = base["lines"] - cand["lines"]
        verdict = "same output" + (
            f"; {base['lines']} → {cand['lines']} lines executed" if saved > max(3, base["lines"] * 0.05)
            else "; about the same number of lines executed on this input")
        if base["calls"] > cand["calls"] + 1:
            verdict += f", {base['calls']} → {cand['calls']} function calls"
        passed = True
    data.update(passed=passed, verdict=verdict, same_output=cand["status"] == "ok" and cand["stdout"] == base["stdout"])
    candidate = {"code": code, "explanation": explanation, "verified": passed, "verdict": verdict,
                 "diff": unified_diff(ws.code, code), "output": cand["stdout"],
                 "before": {"lines": base["lines"], "calls": base["calls"], "time": base["estimate"].get("time"),
                            "rank": base["estimate"].get("time_rank")},
                 "after": {"lines": cand["lines"], "calls": cand["calls"], "time": estimate.get("time"),
                           "rank": estimate.get("time_rank")}}
    if passed and (ws.speedup is None or not ws.speedup["verified"] or cand["lines"] <= ws.speedup["after"]["lines"]):
        ws.speedup = candidate
    elif ws.speedup is None:
        ws.speedup = candidate
    return ("PASS - " if passed else "FAIL - ") + verdict, data


def tool_compare_runs(ws: Workspace, code: str | None = None, stdin: str | None = None) -> tuple[str, dict]:
    """What-if: run a modified program / input and compare with the original run."""
    if ws.trace is None:
        tool_run_program(ws)
    base = ws.trace
    new_code = code if code else ws.code
    new_stdin = ws.stdin if stdin is None else stdin
    ws.executions += 1
    other = trace_program(new_code, new_stdin, seed=ws.seed, files=ws.files)
    before, after = _var_table(base.get("final_vars", {})), _var_table(other["final_vars"])
    changed = {k: {"before": before.get(k, "(not defined)"), "after": after.get(k, "(not defined)")}
               for k in dict.fromkeys(list(before) + list(after)) if before.get(k) != after.get(k)}
    diverge = None
    for a, b in zip(base.get("steps", []), other["steps"]):
        if a["line"] != b["line"]:
            diverge = {"step": a["i"], "original_line": a["line"], "modified_line": b["line"]}
            break
    data = {
        "original": {"status": base["status"], "stdout": clip(base["stdout"], 600),
                     "steps": len(base.get("steps", []))},
        "modified": {"status": other["status"], "stdout": clip(other["stdout"], 600),
                     "steps": len(other["steps"]),
                     "error": ({"type": other["error"]["type"], "message": other["error"]["message"],
                                "line": other["error"].get("line")} if other["error"] else None)},
        "output_changed": base["stdout"] != other["stdout"],
        "variables_changed": changed,
        "first_divergence": diverge,
    }
    ws.whatif = {"code": new_code, "stdin": new_stdin, "trace": other, "summary": data,
                 "diff": unified_diff(ws.code, new_code)}
    summary = ("output changed" if data["output_changed"] else "same output") + \
        f"; {len(changed)} variable(s) differ; {len(other['steps'])} vs {len(base.get('steps', []))} steps"
    return summary, data


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    properties: dict
    required: tuple[str, ...]
    handler: Callable[..., tuple[str, dict]]


TOOLS: dict[str, Tool] = {t.name: t for t in [
    Tool("analyze_code",
         "Static analysis without running anything: syntax check, likely bugs (undefined names, "
         "off-by-one loops, loops that cannot end, type mix-ups), structure and complexity. "
         "Call it first. Pass `code` to analyse a candidate instead of the learner's program.",
         {"code": {"type": "string", "description": "Program to analyse. Empty string = the learner's program."}},
         ("code",), lambda ws, code="": tool_analyze_code(ws, code or None)),
    Tool("run_program",
         "Execute the program in the sandbox with line-level tracing. Returns the real output, the "
         "error (type, message, line) if it crashed, final variable values, loop iteration counts "
         "and the last executed steps. This is the ground truth about runtime behaviour.",
         {"code": {"type": "string", "description": "Program to run. Empty string = the learner's program."},
          "stdin": {"type": "string", "description": "Input lines for input(). Empty string = the learner's input."}},
         ("code", "stdin"),
         lambda ws, code="", stdin="": tool_run_program(ws, code or None, stdin if stdin else None)),
    Tool("inspect_steps",
         "Look at a range of executed steps of the learner's last run: the line, what happened and "
         "the variable values after each step. Use it to find where a value first went wrong.",
         {"start": {"type": "integer", "description": "First step index (0-based)."},
          "end": {"type": "integer", "description": "One past the last step index (max 40 steps per call)."}},
         ("start", "end"), tool_inspect_steps),
    Tool("variable_history",
         "Every value one variable took during the learner's last run, with the step and line of each change.",
         {"name": {"type": "string", "description": "Variable name."}},
         ("name",), tool_variable_history),
    Tool("test_fix",
         "Run a complete corrected version of the program to verify it. Returns PASS only if it runs "
         "to completion (and matches the expected output when one was given). Always verify a fix "
         "with this tool before presenting it; if it fails, read the new error and try again.",
         {"code": {"type": "string", "description": "The full corrected program."},
          "explanation": {"type": "string", "description": "One or two sentences: what was changed and why."}},
         ("code", "explanation"), tool_test_fix),
    Tool("test_speedup",
         "Check a faster version of the program. It is run on the same input as the original and the "
         "work is counted (lines executed, function calls). PASS only if it prints exactly the same "
         "output and does not do more work. Always verify an optimisation with this tool before "
         "presenting it; a rewrite that changes the output is a different program, not a faster one.",
         {"code": {"type": "string", "description": "The full rewritten program."},
          "explanation": {"type": "string", "description": "One or two sentences: what was changed and why it is faster."}},
         ("code", "explanation"), tool_test_speedup),
    Tool("compare_runs",
         "What-if experiment: run a modified program and/or different input and compare it with the "
         "original run (output, final variables, where execution first diverges).",
         {"code": {"type": "string", "description": "Modified program. Empty string = unchanged."},
          "stdin": {"type": "string", "description": "Different input. Empty string = unchanged."}},
         ("code", "stdin"),
         lambda ws, code="", stdin="": tool_compare_runs(ws, code or None, stdin if stdin else None)),
]}


def _is_placeholder(code) -> bool:
    """Small models sometimes pass a stand-in such as "<program>" instead of real code."""
    if not isinstance(code, str):
        return False
    text = code.strip().lower()
    return bool(text) and "\n" not in text and (
        (text.startswith("<") and text.endswith(">"))
        or text in ("program", "the program", "code", "the code", "same", "original", "..."))


def call_tool(ws: Workspace, name: str, args: dict) -> tuple[bool, str, dict]:
    """Run a tool by name. Returns (ok, one-line summary, observation data)."""
    tool = TOOLS.get(name)
    if tool is None:
        return False, f"Unknown tool `{name}`", {"tool_error": f"unknown tool {name}; use one of {sorted(TOOLS)}"}
    missing = [key for key in tool.required if key not in args]
    known = {k: v for k, v in args.items() if k in tool.properties}
    for key in missing:  # tolerate omitted optional-in-spirit string arguments
        if tool.properties[key]["type"] == "string":
            known[key] = ""
        else:
            return False, f"`{name}` needs `{key}`", {"tool_error": f"missing required argument {key}"}
    if name not in ("test_fix", "test_speedup") and _is_placeholder(known.get("code")):
        known["code"] = ""  # "<program>" and the like mean "the learner's program"
    ws.tool_calls += 1
    try:
        summary, data = tool.handler(ws, **known)
    except Exception as exc:  # noqa: BLE001 - a tool failure is an observation, not a crash
        return False, f"{name} failed: {exc}", {"tool_error": f"{type(exc).__name__}: {exc}"}
    return "tool_error" not in data, summary, data
