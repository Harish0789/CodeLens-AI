"""Build the execution-trace dataset described in the project report.

    python -m scripts.build_dataset

Every sample program (correct examples, buggy programs and their reference
fixes) is executed in the sandbox and written as one JSON line with the schema

    id, language, source_code, input, trace[], output, error, bug_type,
    explanation, hint

where each trace entry holds line_number, variables, control_flow and
call_stack for one execution step.  Output: datasets/execution_traces.jsonl
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.agents.knowledge import diagnose  # noqa: E402
from app.analyzer.static import analyze  # noqa: E402
from app.config import DATASET_DIR  # noqa: E402
from app.data.samples import BUGS, EXAMPLES  # noqa: E402
from app.execution.trace import focus_locals, trace_program  # noqa: E402


def record(sample_id: str, code: str, stdin: str, bug_type: str | None, hint: str) -> dict:
    analysis = analyze(code)
    trace = trace_program(code, stdin)
    steps = []
    for step in trace["steps"]:
        flow = {"event": step["event"]}
        if "branch" in step:
            flow["branch_taken"] = step["branch"]
        if "iter" in step:
            flow["loop_iteration"] = step["iter"]
        if step.get("calls"):
            flow["calls"] = step["calls"]
        steps.append({
            "step": step["i"], "line_number": step["line"],
            "variables": {k: v["r"] for k, v in focus_locals(step).items()
                          if v["t"] not in ("function", "class", "module")},
            "control_flow": flow,
            "call_stack": [f["func"] for f in step["stack"] if "func" in f],
            "explanation": step.get("note", ""),
        })
    error = None
    if not analysis["ok"]:
        err = analysis["syntax_error"]
        error = {"type": err["type"], "message": err["message"], "line": err["line"]}
    elif trace["error"]:
        error = {"type": trace["error"]["type"], "message": trace["error"]["message"],
                 "line": trace["error"].get("line")}
    explanation = ""
    if error or bug_type:
        diag = diagnose(code, analysis, trace if analysis["ok"] else None)
        explanation = " ".join(f.text for f in diag["firings"][:2]) or \
            (trace["error"] or {}).get("friendly", "")
    return {"id": sample_id, "language": "Python", "source_code": code, "input": stdin,
            "trace": steps, "output": trace["stdout"], "status": trace["status"], "error": error,
            "bug_type": bug_type, "explanation": explanation, "hint": hint}


def main() -> None:
    DATASET_DIR.mkdir(exist_ok=True)
    rows = []
    for example in EXAMPLES:
        rows.append(record(example["id"], example["code"], example.get("stdin", ""), None, ""))
    for bug in BUGS:
        stdin = bug.get("stdin", "")
        rows.append(record(bug["id"], bug["code"], stdin, bug["bug_type"], bug["hint"]))
        if bug.get("fixed"):
            rows.append(record(bug["id"] + "__fixed", bug["fixed"], stdin, None, ""))
    path = DATASET_DIR / "execution_traces.jsonl"
    with open(path, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    steps = sum(len(r["trace"]) for r in rows)
    kinds: dict[str, int] = {}
    for row in rows:
        kinds[row["bug_type"] or "correct"] = kinds.get(row["bug_type"] or "correct", 0) + 1
    summary = {"records": len(rows), "trace_steps": steps, "by_bug_type": kinds}
    (DATASET_DIR / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"Wrote {len(rows)} records / {steps} trace steps to {path}")
    print(json.dumps(kinds, indent=2))


if __name__ == "__main__":
    main()
