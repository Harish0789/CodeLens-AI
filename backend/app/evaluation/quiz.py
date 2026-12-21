"""Tracing quiz - "predict the execution" questions generated from a real trace.

The correct answers are *measured* (taken from the trace of the learner's own
program), and the wrong options are the mistakes people really make: an
earlier value of the same variable, one iteration too many or too few.
Answers stay on the server until the quiz is submitted.
"""
from __future__ import annotations

import hashlib
import random
import re
import time
import uuid

from ..analyzer.source import try_index
from ..execution.trace import loop_summary, trace_program, variable_history
from . import store

MAX_QUESTIONS = 5
_open: dict[str, dict] = {}  # quiz_id -> {"answers": [...], "created": ts}


def _number(text: str) -> float | None:
    try:
        return float(text)
    except ValueError:
        return None


def _fmt(value: float, like: str) -> str:
    return str(int(value)) if re.fullmatch(r"-?\d+", like) else f"{value:g}"


def _options(correct: str, pool: list[str], rng: random.Random) -> tuple[list[str], int] | None:
    """Four distinct options containing ``correct`` at a random position."""
    wrong = [p for p in dict.fromkeys(pool) if p != correct]
    number = _number(correct)
    if number is not None:
        for delta in (1, -1, 2, -2, 10):
            wrong.append(_fmt(number + delta, correct))
        if number not in (0, 1):
            wrong.append(_fmt(number * 2, correct))
    else:
        wrong += ["None", "0", "an error is raised"]
    wrong = [w for w in dict.fromkeys(wrong) if w != correct][:3]
    if len(wrong) < 3:
        return None
    options = wrong + [correct]
    rng.shuffle(options)
    return options, options.index(correct)


def generate(code: str, stdin: str = "", seed: int | None = None, files: dict | None = None) -> dict:
    trace = trace_program(code, stdin, seed=seed, files=files)
    index = try_index(code)
    if index is None or not trace["steps"]:
        return {"quiz_id": None, "questions": [],
                "reason": "The program must run at least one line before a quiz can be built."}
    rng = random.Random(int(hashlib.sha1(code.encode()).hexdigest()[:8], 16))
    steps = trace["steps"]
    made: list[dict] = []

    def add(kind: str, prompt: str, correct: str, pool: list[str], why: str, line: int | None = None):
        built = _options(correct, pool, rng)
        if built and not any(q["prompt"] == prompt for q in made):
            made.append({"kind": kind, "prompt": prompt, "options": built[0], "answer": built[1],
                         "why": why, "line": line})

    histories = {}
    for step in steps:
        for ch in step["changes"]:
            if ch["kind"] in ("new", "upd") and ch["type"] in ("int", "float", "str", "bool", "list"):
                histories.setdefault(ch["name"], variable_history(trace, ch["name"]))
    busy = sorted(histories.items(), key=lambda kv: -len(kv[1]))

    # 1. final value of the variable that changes most
    for name, history in busy[:2]:
        values = [h["value"] for h in history]
        if len(values) >= 2 and len(values[-1]) <= 30:
            chain = " → ".join(values[-7:])
            add("final-value", f"What is the value of `{name}` when the program stops?",
                values[-1], values[:-1][::-1],
                f"`{name}` took the values {chain}; the last change happened on line {history[-1]['line']}.",
                history[-1]["line"])

    # 2. value right after a specific update in the middle of the run
    for name, history in busy[:3]:
        if len(history) >= 4:
            k = len(history) // 2
            h = history[k]
            nth = sum(1 for x in history[:k + 1] if x["line"] == h["line"])
            values = [x["value"] for x in history]
            if len(h["value"]) <= 30:
                add("value-at-step",
                    f"Right after line {h['line']} (`{index.line_text(h['line']).strip()}`) runs for "
                    f"the {_ordinal(nth)} time, what is `{name}`?",
                    h["value"], values[max(0, k - 2):k] + values[k + 1:k + 3],
                    f"Before that step `{name}` was {h['before'] or 'not defined'}; the line changed it "
                    f"to {h['value']} (step {h['step'] + 1}).", h["line"])
            break

    # 3. loop iteration count
    for lp in loop_summary(trace)[:2]:
        n = lp["iterations"]
        add("loop-count",
            f"How many times does the body of the loop on line {lp['line']} "
            f"(`{index.line_text(lp['line']).strip()}`) run?",
            str(n), [str(n - 1), str(n + 1)],
            f"The trace shows the loop body starting {n} time(s).", lp["line"])

    # 4. how often a condition is true
    conditions: dict[int, list[bool]] = {}
    for step in steps:
        if "branch" in step and "iter" not in step and index.line_text(step["line"]).lstrip().startswith(("if", "elif")):
            conditions.setdefault(step["line"], []).append(step["branch"])
    for line, outcomes in list(conditions.items())[:1]:
        if len(outcomes) >= 2:
            yes = sum(outcomes)
            add("branch-count",
                f"The condition on line {line} (`{index.line_text(line).strip()}`) is checked "
                f"{len(outcomes)} times. How many times is it True?",
                str(yes), [str(len(outcomes) - yes), str(len(outcomes)), "0"],
                f"It was True {yes} time(s) and False {len(outcomes) - yes} time(s).", line)

    # 5. function calls / recursion depth
    calls: dict[str, int] = {}
    for step in steps:
        if step.get("calls"):
            calls[step["calls"]] = calls.get(step["calls"], 0) + 1
    for name, n in sorted(calls.items(), key=lambda kv: -kv[1])[:1]:
        if n >= 2:
            add("call-count", f"How many times is the function `{name}` called in total?",
                str(n), [str(n - 1), str(n + 1), str(trace["stats"]["max_depth"])],
                f"The trace records {n} calls of `{name}`; the deepest call stack had "
                f"{trace['stats']['max_depth']} frame(s) above the main program.")

    # 6. the error, if the run failed
    if trace["error"] and trace["error"].get("line"):
        err = trace["error"]
        lines = [str(n) for n in sorted(trace["stats"]["line_counts"])]
        add("error-line", "On which line does the program stop with an error?",
            str(err["line"]), [ln for ln in lines if ln != str(err["line"])][::-1],
            f"{err['type']}: {err['message']} (line {err['line']}).", err["line"])
        add("error-type", "Which error does this program raise?", err["type"],
            ["ZeroDivisionError", "IndexError", "NameError", "TypeError", "ValueError", "KeyError"],
            err.get("friendly", err["message"]), err["line"])

    # 7. the output
    out = trace["stdout"].strip()
    if out and "\n" not in out and len(out) <= 40 and not trace["error"]:
        numbers = re.findall(r"-?\d+", out)
        pool = []
        if numbers:
            last = numbers[-1]
            for name, history in busy[:2]:
                for h in history[:-1][::-1][:3]:
                    if _number(h["value"]) is not None:
                        pool.append(out[:out.rfind(last)] + h["value"] + out[out.rfind(last) + len(last):])
            for delta in (1, -1, 2):
                pool.append(out[:out.rfind(last)] + str(int(last) + delta) + out[out.rfind(last) + len(last):])
            add("output", "What does the program print?", out, pool,
                f"The only output is produced on line {steps[-1]['line']}: `{out}`.", steps[-1]["line"])

    kinds_seen: set[str] = set()
    chosen = []
    for q in made:  # one question per kind first, then fill up
        if q["kind"] not in kinds_seen:
            kinds_seen.add(q["kind"])
            chosen.append(q)
    chosen += [q for q in made if q not in chosen]
    chosen = chosen[:MAX_QUESTIONS]
    if not chosen:
        return {"quiz_id": None, "questions": [],
                "reason": "This program is too simple to quiz - try one with a loop or a function."}

    quiz_id = uuid.uuid4().hex[:12]
    _open[quiz_id] = {"created": time.time(), "questions": chosen}
    for stale in [k for k, v in _open.items() if time.time() - v["created"] > 3600]:
        _open.pop(stale, None)
    return {"quiz_id": quiz_id, "reason": None,
            "questions": [{"id": i, "kind": q["kind"], "prompt": q["prompt"], "options": q["options"],
                           "line": q["line"]} for i, q in enumerate(chosen)]}


def _ordinal(n: int) -> str:
    if 10 <= n % 100 <= 20:
        return f"{n}th"
    return f"{n}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def grade(quiz_id: str, answers: dict[str, int], duration_ms: float) -> dict | None:
    quiz = _open.pop(quiz_id, None)
    if quiz is None:
        return None
    results = []
    for i, q in enumerate(quiz["questions"]):
        picked = answers.get(str(i))
        results.append({"id": i, "correct": picked == q["answer"], "answer": q["answer"],
                        "picked": picked, "why": q["why"]})
    correct = sum(r["correct"] for r in results)
    store.record_quiz(quiz_id=quiz_id, total=len(results), correct=correct,
                      duration_ms=duration_ms, kinds=[q["kind"] for q in quiz["questions"]])
    return {"total": len(results), "correct": correct, "results": results,
            "seconds": round(duration_ms / 1000, 1)}
