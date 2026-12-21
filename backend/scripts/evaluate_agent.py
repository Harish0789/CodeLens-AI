"""Benchmark the debugging agent on the CodeLens bug set.

    python -m scripts.evaluate_agent                 (rule-based brain)
    python -m scripts.evaluate_agent --brain claude  (needs ANTHROPIC_API_KEY)
    python -m scripts.evaluate_agent --brain local   (needs Ollama running)

For every faulty program the agent is asked to debug it exactly as a learner
would: it sees the code and the input, and the expected output only for logic
errors (where nothing crashes, so a learner has to say what "right" means).

Two outcomes are measured per program:

* verified - the agent produced a fix and the sandbox ran it to completion;
* correct  - that fix also prints what the *reference solution* prints.  The
  reference output is never shown to the agent for crash-type bugs, so this
  is an independent check that the fix is right, not merely non-crashing.

Results are written to docs/evaluation_results.json and .md.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.agents.runner import run_agent  # noqa: E402
from app.agents.workspace import normalise_output  # noqa: E402
from app.config import PROJECT_DIR  # noqa: E402
from app.data.samples import BUGS  # noqa: E402
from app.execution.trace import quick_run  # noqa: E402


def evaluate(brain: str, only: str | None = None) -> dict:
    rows = []
    for bug in BUGS:
        if only and only not in bug["id"]:
            continue
        stdin = bug.get("stdin", "")
        reference = None
        if bug.get("fixed"):
            ref = quick_run(bug["fixed"], stdin)
            if ref["status"] != "ok":
                raise SystemExit(f"Reference solution of {bug['id']} does not run: {ref['error']}")
            reference = ref["stdout"]
        shown = reference if bug.get("give_expected") else None
        started = time.perf_counter()
        final = None
        for event in run_agent(code=bug["code"], stdin=stdin, goal="debug",
                               expected_output=shown, brain=brain, record=False):
            if event["type"] in ("final", "error"):
                final = event
        seconds = round(time.perf_counter() - started, 2)
        verified = bool(final and final.get("verified"))
        output = (final.get("fix") or {}).get("output", "") if final and final.get("fix") else ""
        correct = verified and (reference is None
                                or normalise_output(output) == normalise_output(reference))
        rows.append({"id": bug["id"], "title": bug["title"], "bug_type": bug["bug_type"],
                     "verified": verified, "correct": correct,
                     "has_reference": reference is not None,
                     "brain": (final or {}).get("brain", brain), "seconds": seconds,
                     "rounds": (final or {}).get("stats", {}).get("rounds", 0),
                     "tool_calls": (final or {}).get("stats", {}).get("tool_calls", 0),
                     "patches": [p["title"] for p in (final or {}).get("patches", [])]})
        mark = "OK  " if correct else ("RUNS" if verified else "FAIL")
        print(f"{mark} {bug['id']:<28} {bug['bug_type']:<18} {seconds:5.1f}s  "
              f"{'; '.join(rows[-1]['patches'])[:70]}")

    by_type: dict[str, dict] = {}
    for row in rows:
        slot = by_type.setdefault(row["bug_type"], {"total": 0, "verified": 0, "correct": 0})
        slot["total"] += 1
        slot["verified"] += row["verified"]
        slot["correct"] += row["correct"]
    total = len(rows)
    return {
        "brain": brain, "programs": total,
        "verified": sum(r["verified"] for r in rows),
        "correct": sum(r["correct"] for r in rows),
        "verified_rate": round(100 * sum(r["verified"] for r in rows) / total, 1) if total else 0,
        "correct_rate": round(100 * sum(r["correct"] for r in rows) / total, 1) if total else 0,
        "avg_seconds": round(sum(r["seconds"] for r in rows) / total, 2) if total else 0,
        "avg_tool_calls": round(sum(r["tool_calls"] for r in rows) / total, 1) if total else 0,
        "by_type": by_type, "rows": rows,
    }


def to_markdown(result: dict) -> str:
    md = [f"# Agent benchmark - brain: {result['brain']}", "",
          f"- Programs: **{result['programs']}**",
          f"- Fix verified by re-execution: **{result['verified']} ({result['verified_rate']}%)**",
          f"- Fix also matches the reference solution's output: **{result['correct']} "
          f"({result['correct_rate']}%)**",
          f"- Average time per program: {result['avg_seconds']} s, average tool calls: "
          f"{result['avg_tool_calls']}", "",
          "## By bug type", "", "| Bug type | Programs | Verified | Correct |", "| --- | --- | --- | --- |"]
    for kind, slot in sorted(result["by_type"].items()):
        md.append(f"| {kind} | {slot['total']} | {slot['verified']} | {slot['correct']} |")
    md += ["", "## Per program", "", "| Program | Bug type | Result | Rounds | What the agent changed |",
           "| --- | --- | --- | --- | --- |"]
    for row in result["rows"]:
        outcome = "correct" if row["correct"] else ("runs, wrong output" if row["verified"] else "not fixed")
        md.append(f"| {row['title']} | {row['bug_type']} | {outcome} | {row['rounds']} | "
                  f"{'; '.join(row['patches']) or '-'} |")
    return "\n".join(md) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--brain", default="offline", choices=["offline", "claude", "local"])
    parser.add_argument("--only", help="only run bugs whose id contains this text")
    parser.add_argument("--no-save", action="store_true")
    args = parser.parse_args()
    result = evaluate(args.brain, args.only)
    print(f"\n{result['correct']}/{result['programs']} correct ({result['correct_rate']}%), "
          f"{result['verified']}/{result['programs']} verified ({result['verified_rate']}%)")
    if not args.no_save and not args.only:
        docs = PROJECT_DIR / "docs"
        docs.mkdir(exist_ok=True)
        suffix = "" if args.brain == "offline" else f"_{args.brain}"
        (docs / f"evaluation_results{suffix}.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        (docs / f"evaluation_results{suffix}.md").write_text(to_markdown(result), encoding="utf-8")
        print(f"Saved to {docs / ('evaluation_results' + suffix + '.md')}")


if __name__ == "__main__":
    main()
