"""Tutor agent: writes explanations that are grounded in the real execution.

Nothing here guesses what a program does.  Every sentence is assembled from
the AST (what the line *is*) and the trace (what the line *did*): iteration
counts, the values a variable took, what was printed.
"""
from __future__ import annotations

import ast
import re

from ..analyzer.source import SourceIndex, assigned_names
from ..execution.errors import LIMIT_KNOWLEDGE, knowledge_for
from ..execution.trace import loop_summary, variable_history
from . import learning, structures

MAX_STATEMENTS = 28


def chain(values: list[str], limit: int = 8) -> str:
    """`1 -> 2 -> 6` with a tail marker when the list is long."""
    shown = [f"`{v}`" for v in values[:limit]]
    text = " → ".join(shown)
    if len(values) > limit:
        text += f" → … ({len(values)} values, ending at `{values[-1]}`)"
    return text


def printed_by_line(trace: dict) -> dict[int, list[str]]:
    out: dict[int, list[str]] = {}
    prev = 0
    for step in trace["steps"]:
        text = trace["stdout"][prev:step["out"]]
        prev = step["out"]
        if text.strip():
            out.setdefault(step["line"], []).append(text.rstrip("\n"))
    return out


# ------------------------------------------------------------------ purpose
def detect_purpose(index: SourceIndex) -> str | None:
    """Recognise a few classic programs so the summary can name them."""
    src = index.source
    low = src.lower()
    tree = index.tree
    for name, fn in index.functions().items():
        calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Name) and n.func.id == name]
        if not calls:
            continue
        for ret in (n for n in ast.walk(fn) if isinstance(n, ast.Return) and n.value is not None):
            inner = [c for c in ast.walk(ret.value) if c in calls]
            if len(inner) >= 2 and isinstance(ret.value, ast.BinOp) and isinstance(ret.value.op, ast.Add):
                return f"computes Fibonacci numbers recursively with `{name}`"
            if inner and isinstance(ret.value, ast.BinOp) and isinstance(ret.value.op, ast.Mult):
                return f"computes a factorial recursively with `{name}` (n × {name}(n - 1))"
            if inner and isinstance(ret.value, ast.BinOp) and isinstance(ret.value.op, ast.Add):
                return f"adds up a series recursively with `{name}`"
        if re.search(r"mid\s*=", src):
            return f"searches a sorted sequence by repeatedly halving it (binary search) in `{name}`"
        return f"solves a problem recursively with `{name}`"
    if re.search(r"(\w+)\s*,\s*(\w+)\s*=\s*\2\s*,\s*\1\s*%\s*\2", src):
        return "computes the greatest common divisor with Euclid's algorithm"
    if re.search(r"(\w+)\s*,\s*(\w+)\s*=\s*\2\s*,\s*\1\s*\+\s*\2", src):
        return "generates the Fibonacci sequence"
    if re.search(r"mid\s*=\s*\(?.*\)?\s*//\s*2", src):
        return "searches a sorted sequence by repeatedly halving it (binary search)"
    swaps = re.search(r"(\w+)\[(\w+)\]\s*,\s*\1\[(.+?)\]\s*=\s*\1\[\3\]\s*,\s*\1\[\2\]", src)
    nested = any(isinstance(n, ast.For) and any(isinstance(m, (ast.For, ast.While)) for m in ast.walk(n)
                                                 if m is not n) for n in ast.walk(tree))
    if swaps and nested:
        return "sorts a list by repeatedly swapping out-of-order elements (bubble / selection sort)"
    if "[::-1]" in src and "==" in src:
        return "checks whether a sequence reads the same backwards (palindrome check)"
    if "[::-1]" in src:
        return "reverses a sequence"
    if re.search(r"%\s*\w+\s*==\s*0", src) and re.search(r"range\(\s*2", src):
        return "tests divisibility in a loop (prime / divisor check)"
    if re.search(r"\.get\(\s*\w+\s*,\s*0\s*\)\s*\+\s*1", src) or "Counter(" in src:
        return "counts how often each item occurs"
    for node in ast.walk(tree):
        if not isinstance(node, (ast.For, ast.While)):
            continue
        for sub in ast.walk(node):
            target = op = None
            if isinstance(sub, ast.AugAssign) and isinstance(sub.target, ast.Name):
                target, op = sub.target.id, sub.op
            elif (isinstance(sub, ast.Assign) and isinstance(sub.targets[0], ast.Name)
                  and isinstance(sub.value, ast.BinOp)
                  and any(isinstance(x, ast.Name) and x.id == sub.targets[0].id
                          for x in ast.walk(sub.value))):
                target, op = sub.targets[0].id, sub.value.op
            if target and isinstance(op, ast.Mult):
                what = "the factorial" if "fact" in low else "a running product"
                return f"computes {what} by multiplying `{target}` inside a loop"
            if target and isinstance(op, ast.Add):
                if "avg" in low or "average" in low or "mean" in low:
                    return f"adds up values in `{target}` to compute an average"
                return f"adds up values into `{target}` inside a loop"
        for sub in ast.walk(node):
            if isinstance(sub, ast.If) and isinstance(sub.test, ast.Compare) and len(sub.test.ops) == 1:
                if isinstance(sub.test.ops[0], (ast.Gt, ast.Lt)) and any(
                        isinstance(s, ast.Assign) for s in sub.body):
                    word = "largest" if isinstance(sub.test.ops[0], ast.Gt) else "smallest"
                    return f"scans the items to find the {word} one"
                if isinstance(sub.test.ops[0], ast.Eq):
                    return "scans the items looking for a match (linear search)"
    if re.search(r"%\s*2\s*==\s*0", src):
        return "checks whether a number is even or odd"
    return None


# ------------------------------------------------------------- line by line
def describe_statement(stmt: ast.stmt, index: SourceIndex, trace: dict, printed: dict) -> str:
    line = stmt.lineno
    counts = trace["stats"]["line_counts"]
    runs = counts.get(line, 0)
    seg = index.segment

    def values_at(names: list[str]) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        for step in trace["steps"]:
            if step["line"] != line:
                continue
            for ch in step["changes"]:
                if ch["name"] in names and ch["kind"] in ("new", "upd"):
                    found.setdefault(ch["name"], []).append(ch["after"])
        return found

    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
        called = sum(1 for s in trace["steps"] if s.get("calls") == stmt.name)
        params = ", ".join(a.arg for a in stmt.args.args)
        return (f"defines the function `{stmt.name}({params})`; its body ran "
                f"**{called} time(s)** in this execution.")
    if isinstance(stmt, ast.ClassDef):
        methods = [n.name for n in stmt.body if isinstance(n, ast.FunctionDef)]
        return f"defines the class `{stmt.name}`" + (
            f" with the methods {', '.join('`' + m + '`' for m in methods)}." if methods else ".")
    if runs == 0:
        return "did **not run** in this execution."
    if isinstance(stmt, (ast.Import, ast.ImportFrom)):
        return "imports " + ", ".join(f"`{a.asname or a.name}`" for a in stmt.names) + "."
    if isinstance(stmt, ast.For):
        iterations = [s for s in trace["steps"] if s["line"] == line and s.get("branch")]
        names = assigned_names(stmt)
        seen = values_at(names)
        detail = ""
        if names and seen.get(names[0]):
            detail = f" (`{names[0]}` = {', '.join(seen[names[0]][:8])}" + (
                ", …)" if len(seen[names[0]]) > 8 else ")")
        return (f"repeats the indented block once for each value of `{seg(stmt.target)}` in "
                f"`{seg(stmt.iter)}`; in this run: **{len(iterations)} iteration(s)**{detail}.")
    if isinstance(stmt, ast.While):
        iterations = sum(1 for s in trace["steps"] if s["line"] == line and s.get("branch"))
        return (f"repeats the indented block while `{seg(stmt.test)}` is True; in this run the "
                f"body ran **{iterations} time(s)**.")
    if isinstance(stmt, ast.If):
        yes = sum(1 for s in trace["steps"] if s["line"] == line and s.get("branch") is True)
        no = sum(1 for s in trace["steps"] if s["line"] == line and s.get("branch") is False)
        return f"checks `{seg(stmt.test)}`; it was True **{yes}** time(s) and False **{no}** time(s)."
    if isinstance(stmt, ast.Return):
        returned = [s["ret"]["r"] for s in trace["steps"]
                    if s["line"] == line and s["event"] == "return" and s.get("ret")]
        what = f"`{seg(stmt.value)}`" if stmt.value is not None else "nothing (None)"
        return f"returns {what} to the caller" + (f"; returned {chain(returned, 6)}." if returned else ".")
    if isinstance(stmt, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
        names = assigned_names(stmt)
        seen = values_at(names)
        value = stmt.value
        reads_input = value is not None and any(
            isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "input"
            for n in ast.walk(value))
        if reads_input:
            conv = next((n.func.id for n in ast.walk(value) if isinstance(n, ast.Call)
                         and isinstance(n.func, ast.Name) and n.func.id in ("int", "float")), None)
            how = f", converts it with `{conv}()`" if conv else " (as text)"
            got = "; ".join(f"here `{n}` = {v[0]}" for n, v in seen.items())
            return f"reads a line of input{how} and stores it in `{', '.join(names)}`" + (
                f" ({got})." if got else ".")
        if not names:
            return f"stores a value into `{seg(stmt.targets[0] if isinstance(stmt, ast.Assign) else stmt.target)}`" \
                   + (f" ({runs} times)." if runs > 1 else ".")
        parts = []
        for name in names:
            vals = seen.get(name, [])
            if not vals:
                parts.append(f"assigns `{name}` (the value did not change)")
            elif runs == 1 or len(vals) == 1:
                verb = "updates" if isinstance(stmt, ast.AugAssign) else "sets"
                parts.append(f"{verb} `{name}` to `{vals[0]}`")
            else:
                parts.append(f"updates `{name}` on every pass: {chain(vals)}")
        return "; ".join(parts) + "."
    if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
        func = stmt.value.func
        if isinstance(func, ast.Name) and func.id == "print":
            outs = printed.get(line, [])
            if not outs:
                return "prints an empty line."
            if len(outs) == 1:
                return f"prints `{outs[0][:100]}`."
            sample = ", ".join(f"`{o[:40]}`" for o in outs[:4])
            return f"prints on each of its {len(outs)} runs: {sample}" + (", …" if len(outs) > 4 else "") + "."
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            seen = values_at([func.value.id])
            effect = f"; `{func.value.id}` becomes {chain(seen[func.value.id], 4)}" if seen.get(func.value.id) else ""
            return f"calls `.{func.attr}()` on `{func.value.id}`{effect}."
        return f"calls `{seg(func)}(…)`" + (f" ({runs} times)." if runs > 1 else ".")
    if isinstance(stmt, ast.Break):
        return "leaves the loop immediately (`break`)."
    if isinstance(stmt, ast.Continue):
        return "skips to the next iteration (`continue`)."
    if isinstance(stmt, ast.Try):
        return "starts a `try` block: errors raised inside it are handled by the `except` part."
    if isinstance(stmt, ast.Pass):
        return "does nothing (`pass` is a placeholder)."
    return f"runs {runs} time(s)."


def walkthrough(index: SourceIndex, trace: dict) -> list[str]:
    printed = printed_by_line(trace)
    rows = []
    for line, stmt in sorted(index.stmt_at.items())[:MAX_STATEMENTS]:
        code = index.line_text(line).strip()
        if len(code) > 70:
            code = code[:69] + "…"
        rows.append(f"**Line {line}** `{code}` — {describe_statement(stmt, index, trace, printed)}")
    return rows


def value_table(trace: dict, limit: int = 8) -> str:
    names: dict[str, list[str]] = {}
    for step in trace["steps"]:
        for ch in step["changes"]:
            # objects are described under "Data structures"; their repr is too long for a table
            if ch["kind"] in ("new", "upd") and ch["type"] not in ("function", "class", "module", "object"):
                names.setdefault(ch["name"], []).append(ch["after"])
    if not names:
        return ""
    rows = ["| Variable | Values during the run |", "| --- | --- |"]
    for name, values in list(names.items())[:limit]:
        rows.append(f"| `{name}` | {chain(values, 9)} |")
    return "\n".join(rows)


def run_summary(trace: dict) -> str:
    parts = [f"it executed **{len(trace['steps'])} steps**"]
    if trace["inputs_used"]:
        parts.append("read the input " + ", ".join(f"`{x}`" for x in trace["inputs_used"]))
    out = trace["stdout"].strip()
    if out:
        last = out.splitlines()[-1]
        parts.append(f"and printed `{last[:90]}`" + (" as its last line" if "\n" in out else ""))
    else:
        parts.append("and printed nothing")
    return ", ".join(parts)


def structures_story(trace: dict, source: str | None = None) -> list[str]:
    """Markdown blocks describing the structures the program built, including ones the agent was taught."""
    md: list[str] = []
    final = trace.get("final_vars") or {}
    if source:
        try:
            taught = learning.recognise(final, learning.class_facts(SourceIndex(source)), trace.get("steps"))
        except (SyntaxError, ValueError):
            taught = []
        for item in taught:
            how = "recognised from how it behaved in this run" if item.get("builtin") else "a structure I was taught"
            md.append(f"**`{item['name']}` is a {item['kind']}** ({how}; class `{item['value'].get('cls')}`)")
            md.extend(f"- {fact}" for fact in item["facts"])
    for item in structures.find(final):
        where = f" (kept inside the `{item['holder']}` object)" if item["holder"] else ""
        md.append(f"**`{item['name']}` is a {item['kind']}**{where}")
        md.extend(f"- {fact}" for fact in item["facts"])
    return md


def explain_program(source: str, analysis: dict, trace: dict) -> str:
    index = SourceIndex(source)
    purpose = detect_purpose(index)
    st = analysis["structure"]
    shape = []
    if st["functions"]:
        shape.append(f"{len(st['functions'])} function(s)")
    if st["loops"]:
        shape.append(f"{len(st['loops'])} loop(s)")
    if st["branches"]:
        shape.append(f"{st['branches']} decision(s)")
    built = structures.find(trace.get("final_vars") or {})
    if built and (purpose is None or st["classes"]):
        first = built[0]
        lead = (f"This program **builds a {first['kind']}** (`{first['name']}`, {first['nodes']} node(s))"
                + (f" using the class{'es' if len(st['classes']) > 1 else ''} "
                   + ", ".join(f"`{c['name']}`" for c in st["classes"][:3]) if st["classes"] else "") + ".")
    else:
        lead = f"This program **{purpose}**." if purpose else \
            "This program is built from " + (", ".join(shape) if shape else "a few straight-line statements") + "."
    md = ["### What this program does", f"{lead} When it ran, {run_summary(trace)}."]
    if trace["error"]:
        err = trace["error"]
        md.append(f"> It did **not finish**: {err['type']} on line {err.get('line')} — "
                  f"{err['friendly']} Use **Debug & Fix** to find the cause.")
    md.append("### Step by step")
    md.extend(f"{i}. {row}" for i, row in enumerate(walkthrough(index, trace), 1))
    story = structures_story(trace, source)
    if story:
        md += ["### Data structures at the end of the run"] + story
    table = value_table(trace)
    if table:
        md += ["### How the values changed", table]
    loops = loop_summary(trace)
    cx = analysis["complexity"]
    md.append("### Efficiency")
    md.append(f"- **Time {cx['time']}** — {cx['time_reasons'][0]}")
    md.append(f"- **Space {cx['space']}** — {cx['space_reasons'][0]}")
    if loops:
        md.append("- Measured in this run: " + ", ".join(
            f"loop on line {lp['line']} ran {lp['iterations']}×" for lp in loops[:4]) + ".")
    return "\n\n".join(_join_lists(md))


def _join_lists(blocks: list[str]) -> list[str]:
    """Keep consecutive list items in one markdown block."""
    out: list[str] = []
    for block in blocks:
        is_item = bool(re.match(r"^(\d+\.|-) ", block))
        if is_item and out and re.match(r"^(\d+\.|-) ", out[-1].splitlines()[-1]):
            out[-1] += "\n" + block
        else:
            out.append(block)
    return out


# -------------------------------------------------------------------- debug
def error_headline(trace: dict, source: str) -> str:
    err = trace["error"]
    lines = source.splitlines()
    line = err.get("line")
    code = lines[line - 1].strip() if line and line <= len(lines) else ""
    where = f" on **line {line}**" + (f": `{code}`" if code else "") if line else ""
    return f"**{err['type']}**{where}"


def debug_report(*, source: str, trace: dict | None, analysis: dict, diagnosis: dict | None,
                 patches: list[dict], fix: dict | None, attempts: int, searched: int = 0,
                 problems: list[str] | None = None) -> str:
    md: list[str] = []
    status = trace["status"] if trace else "syntax_error"
    if not analysis["ok"]:
        err = analysis["syntax_error"]
        md += ["### What went wrong",
               f"**{err['type']}** on **line {err['line']}**: `{err.get('text', '').strip()}`\n\n"
               f"{err['friendly']} Python reports: *{err['message']}*.",
               "### Why", err["hint"]]
        concept = err["concept"]
    elif status == "ok" and diagnosis and ("output_mismatch",) in diagnosis["facts"]:
        md += ["### What went wrong",
               "The program runs without any error, but its output is not the expected one - "
               "a **logic error**.",
               "### Evidence from the run"] + [f"- {e}" for e in diagnosis["evidence"]]
        concept = "A program can be free of errors and still be wrong: always compare the output with what you expect."
    elif trace and trace["error"]:
        err = trace["error"]
        info = LIMIT_KNOWLEDGE.get(status) or knowledge_for(err["type"])
        md += ["### What went wrong", f"{error_headline(trace, source)}\n\n{info['meaning']}"]
        if diagnosis and diagnosis["evidence"]:
            md.append("### Evidence from the run")
            md.extend(f"- {e}" for e in diagnosis["evidence"])
        if diagnosis and diagnosis["firings"]:
            md.append("### Why (root cause)")
            md.extend(f"- {f.text}" for f in diagnosis["firings"][:3])
        else:
            md += ["### Likely causes", info["causes"]]
        concept = info["concept"]
    else:
        md += ["### Result", "The program ran to completion and no bug was detected."]
        concept = ""

    if problems and len(problems) > 1:
        md.append("### Problems met along the way")
        md.append("Repairing the first problem let the program run further, which exposed the next one:")
        md.extend(f"{i}. {p}" for i, p in enumerate(problems, 1))
    if fix and patches:
        md.append("### The fix")
        md.extend(f"{i}. **{p['title']}** — {p['why']}" for i, p in enumerate(patches, 1))
        md.append("```python\n" + fix["code"].rstrip() + "\n```")
        if fix["verified"]:
            shown = fix["output"].strip()
            out = f" and printed:\n\n```\n{shown[:400]}\n```" if shown else " (it prints nothing)."
            extra = f" after testing {searched} candidate edits" if searched else ""
            md.append(f"**Verified by re-execution**{extra}: the corrected program {fix['verdict']}{out}")
        else:
            md.append(f"**Not fully verified**: the corrected program {fix['verdict']}. "
                      f"Treat this as a partial fix and inspect the remaining error.")
    elif status != "ok" or not analysis["ok"]:
        md.append("### How to fix it")
        md.append("The rule-based agent could not construct a fix it was able to verify for this "
                  "case, so it is not proposing one. The diagnosis above tells you where to look; "
                  "an LLM brain can attempt a free-form repair.")
    if concept:
        md.append("### Concept to remember")
        md.append("> " + concept)
    if attempts > 1:
        md.append(f"*The agent needed {attempts} analyse → fix → re-run rounds to reach this result.*")
    return "\n\n".join(_join_lists(md))


def healthy_report(source: str, analysis: dict, trace: dict) -> str:
    md = ["### Result", f"No bug found: the program ran to completion; {run_summary(trace)}."]
    warnings = [i for i in analysis["issues"] if i["severity"] in ("error", "warning")]
    if warnings:
        md.append("### Things worth a second look")
        md.extend(f"- **Line {i['line']}** — {i['message']} *{i['hint']}*" for i in warnings[:6])
        md.append("These did not cause a failure with this input, but they can with other inputs.")
    else:
        md.append("Static analysis found no risky patterns either.")
    md.append("If the output is not what you expected, enter the **expected output** and run the "
              "agent again - it will then search for the logic error.")
    return "\n\n".join(_join_lists(md))


# ---------------------------------------------------------------- questions
def variable_story(trace: dict, name: str, source: str) -> str:
    history = variable_history(trace, name)
    lines = source.splitlines()
    if not history:
        return (f"`{name}` never received a value during this run. Check the spelling, or whether "
                f"the line that assigns it was reached.")
    md = [f"### How `{name}` got its value",
          f"`{name}` changed **{len(history)} time(s)** during the run: "
          f"{chain([h['value'] for h in history], 10)}.", ""]
    for h in history[:12]:
        code = lines[h["line"] - 1].strip() if h["line"] <= len(lines) else ""
        if h["kind"] == "upd":
            md.append(f"- **Step {h['step'] + 1}, line {h['line']}** `{code}` — "
                      f"`{name}` goes from `{h['before']}` to `{h['value']}`.")
        else:
            md.append(f"- **Step {h['step'] + 1}, line {h['line']}** `{code}` — "
                      f"`{name}` is created with the value `{h['value']}`.")
    if len(history) > 12:
        md.append(f"- … and {len(history) - 12} more change(s).")
    md.append(f"\nSo at the end of the run `{name}` = `{history[-1]['value']}`.")
    return "\n".join(md)


def line_story(index: SourceIndex, trace: dict, line: int) -> str:
    stmt = index.stmt_at.get(line)
    code = index.line_text(line).strip()
    if stmt is None:
        return f"Line {line} (`{code}`) is not the start of a statement - it may be blank, a comment or `else:`."
    printed = printed_by_line(trace)
    md = [f"### Line {line}: `{code}`",
          f"This line {describe_statement(stmt, index, trace, printed)}"]
    notes = [s for s in trace["steps"] if s["line"] == line][:6]
    if notes:
        md.append("What happened each time it ran:")
        md.extend(f"- **Step {s['i'] + 1}** — {s.get('note', '')}" for s in notes)
    return "\n\n".join(_join_lists(md))


def loops_story(trace: dict, index: SourceIndex) -> str:
    loops = loop_summary(trace)
    if not loops:
        return "No loop body ran in this execution."
    md = ["### Loop iterations in this run"]
    for lp in loops:
        md.append(f"- **Line {lp['line']}** `{index.line_text(lp['line']).strip()}` — "
                  f"the body ran **{lp['iterations']} time(s)**.")
    return "\n".join(md)


def output_story(trace: dict, index: SourceIndex) -> str:
    printed = printed_by_line(trace)
    if not printed:
        return "The program printed nothing in this run."
    md = ["### Where the output comes from"]
    for line, outs in sorted(printed.items()):
        sample = ", ".join(f"`{o[:50]}`" for o in outs[:5]) + (", …" if len(outs) > 5 else "")
        md.append(f"- **Line {line}** `{index.line_text(line).strip()}` printed {sample}")
    return "\n".join(md)


def calls_story(trace: dict) -> str:
    calls: dict[str, int] = {}
    returns: dict[str, list[str]] = {}
    for step in trace["steps"]:
        if step.get("calls"):
            calls[step["calls"]] = calls.get(step["calls"], 0) + 1
        if step["event"] == "return" and step.get("ret"):
            returns.setdefault(step["func"], []).append(step["ret"]["r"])
    if not calls:
        return "No user-defined function was called in this run."
    md = ["### Function calls in this run",
          f"The call stack reached a maximum depth of **{trace['stats']['max_depth']}**."]
    for name, n in calls.items():
        got = f"; return values in order: {chain(returns.get(name, []), 8)}" if returns.get(name) else ""
        md.append(f"- `{name}` was called **{n} time(s)**{got}.")
    return "\n".join(md)


def complexity_story(analysis: dict, trace: dict | None) -> str:
    cx = analysis["complexity"]
    md = ["### Efficiency", f"**Time complexity: {cx['time']}**"]
    md.extend(f"- {r}" for r in cx["time_reasons"])
    md.append(f"**Space complexity: {cx['space']}**")
    md.extend(f"- {r}" for r in cx["space_reasons"])
    if trace and trace.get("steps"):
        md.append(f"In this run the program executed {len(trace['steps'])} steps.")
    md.append(f"*{cx['note']}*")
    tips = analysis.get("optimizations") or []
    if tips:
        md.append("### What could make it faster")
        md.extend(f"- **Line {t['line']}** — {t['title']}. {t['change']} *({t['now']} → {t['better']})*" for t in tips[:5])
        md.append("Choose the **Optimize** goal and I will apply what I can and prove the output stays the same.")
    elif (analysis.get("algorithm") or {}).get("efficiency"):
        md.append("### Could it be faster?")
        md.append(analysis["algorithm"]["efficiency"])
    return "\n\n".join(_join_lists(md))


def optimize_report(*, source: str, analysis: dict, trace: dict, kept: list[dict], remaining: list[dict],
                    speedup: dict | None, after: dict | None) -> str:
    """What was made faster (with the evidence), what is left to the learner, and what cannot be improved."""
    cx = analysis["complexity"]
    md = ["### Where the time goes",
          f"As written, the structure of the program gives an estimated time complexity of **{cx['time']}**."]
    md.extend(f"- {reason}" for reason in cx["time_reasons"][:4])
    if kept and speedup:
        before, now = speedup["before"], speedup["after"]
        md.append("### What I changed — and checked")
        for item in kept:
            f = item["finding"]
            md.append(f"- **Line {f['line']}: {f['title']}.** {f['problem']} {f['change']} "
                      f"*Cost: {f['now']} → {f['better']}.*")
        md.append("### Evidence from the sandbox")
        md.append("- The rewritten program prints **exactly the same output** as yours on the same input.")
        if before["lines"] - now["lines"] > max(3, before["lines"] * 0.05):
            md.append(f"- Lines executed: **{before['lines']:,} → {now['lines']:,}**"
                      + (f"; function calls: **{before['calls']:,} → {now['calls']:,}**"
                         if before["calls"] > now["calls"] + 1 else "") + ".")
        else:
            md.append(f"- Lines executed on this input: {before['lines']:,} before, {now['lines']:,} after — about "
                      f"the same. That is expected: the saving is inside operations such as `in` and `pop(0)`, "
                      f"which Python performs in one line however long the list is. With a small input there is "
                      f"little to save; the difference grows with the size of the data.")
        if after is not None and before.get("rank") and now.get("rank") and now["rank"] < before["rank"]:
            md.append(f"- Estimated time complexity: **{before['time']} → {now['time']}**.")
        elif after is not None:
            md.append(f"- The structural estimate stays {now['time']}: it counts loops and cannot see every saving. "
                      f"The cost of each change is given above.")
        md.append("> Checked on the input you gave: the two versions agree there, which is evidence, not a "
                  "proof for every input."
                  + (" A set does not keep its items in order, so if you later print or loop over that "
                     "collection, go back to a list for that part."
                     if any(item["finding"]["id"] == "list_membership" for item in kept) else ""))
    else:
        md.append("### Nothing I could safely rewrite")
        md.append("I only keep a rewrite when the sandbox shows the output is unchanged, and I only attempt "
                  "one when the code makes it clear that order and duplicates do not matter."
                  if remaining else
                  "I found none of the constructs that usually waste time, so the program is as efficient as "
                  "its algorithm allows.")
    if remaining:
        md.append("### Worth changing by hand" if kept else "### What you can change")
        for f in remaining[:5]:
            md.append(f"- **Line {f['line']}: {f['title']}.** {f['problem']} {f['change']} "
                      f"*Cost: {f['now']} → {f['better']}.*")
            if f.get("example"):
                md.append("```python\n" + f["example"] + "\n```")
    note = (analysis.get("algorithm") or {}).get("efficiency")
    if note:
        md.append(f"### About the algorithm ({analysis['algorithm']['name']})")
        md.append(note)
    elif not kept and not remaining:
        md.append(f"To go below {cx['time']} you would need a different algorithm, not a different way of "
                  f"writing this one.")
    return "\n\n".join(_join_lists(md))


def whatif_report(summary: dict, description: str) -> str:
    orig, mod = summary["original"], summary["modified"]
    md = ["### What-if experiment", "", f"**Change:** {description}", "",
          "Both versions were executed; this is what actually differs:", ""]
    if mod["error"]:
        md.append(f"- The modified program **fails**: {mod['error']['type']} on line "
                  f"{mod['error'].get('line')} — {mod['error']['message']}")
    if summary["output_changed"]:
        def shown(text: str) -> str:
            lines = text.strip().splitlines()
            return " / ".join(lines[-3:])[:160] if lines else "(nothing)"

        md.append(f"- **Output before:** `{shown(orig['stdout'])}`")
        md.append(f"- **Output after:** `{shown(mod['stdout'])}`")
    else:
        md.append("- The **output is identical**.")
    if summary["variables_changed"]:
        for name, pair in list(summary["variables_changed"].items())[:8]:
            md.append(f"- `{name}`: `{pair['before']}` → `{pair['after']}`")
    else:
        md.append("- All final variable values are the same.")
    md.append(f"- Steps executed: {orig['steps']} → {mod['steps']}.")
    if summary["first_divergence"]:
        d = summary["first_divergence"]
        md.append(f"- Execution first takes a different path at **step {d['step'] + 1}**: the "
                  f"original runs line {d['original_line']}, the modified version line {d['modified_line']}.")
    return "\n".join(md)
