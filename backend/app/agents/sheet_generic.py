"""Study sheet for the traced languages other than Python (C, C++, Java, JavaScript).

The sheet has the same parts and the same shape as the Python one (see sheet.py),
so the page that shows it does not care which language was traced.  What differs
is where the knowledge comes from: there is no syntax tree here, so the loops are
found by the light scan in ``execution/generic.py`` and everything else - the rows,
the values, the working, what each variable is for - is read off the recorded run.
"""
from __future__ import annotations

import re

from ..execution.generic import CIndex
from ..execution.trace import trace_any
from . import concepts, structures
from .sheet import (MAX_BULLETS, MAX_COLUMNS, MAX_SUB, ROLE_TEXT, _cells, _changing, _data, _endpoints,
                    _frame_locals, _frame_present, _inputs, _is_container, _limit_rows, _more, _result_output,
                    _short)

LANGUAGE_NAME = {"c": "C", "cpp": "C++", "java": "Java", "javascript": "JavaScript"}
NULL_WORD = {"c": "NULL", "cpp": "nullptr", "java": "null", "javascript": "null"}
PYTHON_ONLY = re.compile(r"Python|range\(|deque|pop\(0\)|append\(\)|popleft|heapq|\bdict\b|len\(")


def detect_card(index: CIndex, steps: list[dict]) -> concepts.Card | None:
    """The algorithm this program implements, recognised from how its text is written (None: not one we know)."""
    src = " ".join(index.clean.split())
    low = src.lower()
    loops = index.loops()
    nested = any(a is not b and a["line"] < b["line"] <= a["end"] for a in loops for b in loops)
    recursive = set()
    for step in steps:
        names = [f.get("func") for f in step["stack"] if f.get("func") and f.get("func") != "<module>"]
        recursive |= {n for n in names if names.count(n) > 1}
    cards = concepts.CARDS
    if re.search(r"\bmid\w*\s*=\s*\(?\s*\w+\s*\+\s*\(?\s*\w+\s*(?:-\s*\w+\s*\))?\s*\)?\s*(?:/|>>)\s*[12]", src):
        return cards["binary"]
    if nested and re.search(r"(\w+)\s*\[\s*(\w+)\s*\]\s*[<>]\s*\1\s*\[\s*\2\s*\+\s*1\s*\]", src):
        return cards["bubble"]
    if nested and re.search(r"min_?(idx|index|pos)|minindex|smallest", low) and re.search(r"(\w+)\s*\[\s*\w+\s*\]\s*=\s*\1\s*\[", src):
        return cards["selection"]
    if re.search(r"while\s*\(\s*\w+\s*>=\s*0\s*&&\s*\w+\s*\[\s*\w+\s*\]\s*>\s*\w+", src):
        return cards["insertion"]
    for name in recursive:
        plain = re.escape(name.split("::")[-1].split(".")[-1])
        if re.search(rf"return\s+{plain}\s*\([^()]*\)\s*\+\s*{plain}\s*\(", src):
            return cards["fib_rec"]
        if re.search(rf"return\s+\w+\s*\*\s*{plain}\s*\(", src) or re.search(rf"return\s+{plain}\s*\([^()]*\)\s*\*\s*\w+", src):
            return cards["factorial_rec"]
    if re.search(r"(\w+)\s*=\s*(\w+)\s*%\s*(\w+)\s*;\s*\2\s*=\s*\3\s*;\s*\3\s*=\s*\1\s*;", src) or \
            (recursive and re.search(r"\w+\s*\(\s*(\w+)\s*,\s*\w+\s*%\s*\1\s*\)", src)):
        return cards["gcd"]
    if re.search(r"(\w+)\s*=\s*(\w+)\s*\+\s*(\w+)\s*;\s*\2\s*=\s*\3\s*;\s*\3\s*=\s*\1\s*;", src):
        return cards["fib_loop"]
    if loops and re.search(r"\bfact\w*\s*(?:\*=|=\s*fact\w*\s*\*)", low):
        return cards["factorial_loop"]
    if loops and re.search(r"%\s*\w+\s*==\s*0", src) and re.search(r"=\s*2\s*;", src) and "prime" in low:
        return cards["prime"]
    if loops and not nested and re.search(r"if\s*\(\s*\w+\s*\[\s*\w+\s*\]\s*==\s*\w+\s*\)", src):
        return cards["linear"]
    return None


def _adapted(lines, language: str) -> list[str]:
    """A card's sentences without the ones that only make sense in Python."""
    kept = []
    for line in lines:
        if PYTHON_ONLY.search(line):
            continue
        kept.append(re.sub(r"\bNone\b", NULL_WORD.get(language, "null"), line))
    return kept


def _constructor(func: str | None) -> bool:
    """Is this the name of a constructor (C++ `Node::Node`, Java `<init>` / `Node.<init>`, JS `constructor`)?"""
    if not func:
        return False
    if "<init>" in func or func.endswith("constructor"):
        return True
    parts = re.split(r"::|\.", func)
    return len(parts) >= 2 and parts[-1] == parts[-2]


def _state(step: dict, fid: int) -> dict | None:
    """The globals and the variables of frame ``fid`` after this step (None when the frame is not on the stack)."""
    own = _frame_locals(step, fid)
    if own is None:
        return None
    module = _frame_locals(step, 0) or {}
    return _data({**module, **own}) if fid != 0 else _data(own)


def _seen(step: dict) -> dict:
    """What a learner can see at a step: the globals plus the running function's variables."""
    state = _state(step, step["fid"])
    if state is None:
        state = _data(_frame_locals(step, 0) or {})
    module_ids = {v.get("id") for v in (_frame_locals(step, 0) or {}).values() if v.get("id") is not None}
    return {k: v for k, v in state.items()
            if k not in ("this", "self") or v.get("id") not in module_ids}


# -------------------------------------------------------------------- loops
def _passes(header: dict, steps: list[dict]) -> list[dict]:
    """Every executed pass of a loop: {fid, start, end, restart} (end is exclusive)."""
    stops = [k for k, s in enumerate(steps) if s["line"] == header["line"] and s["event"] == "line"]
    fresh: dict[int, bool] = {}
    passes = []
    for pos, k in enumerate(stops):
        fid = steps[k]["fid"]
        if not steps[k].get("branch"):
            fresh[fid] = True
            continue
        nxt = next((h for h in stops[pos + 1:] if steps[h]["fid"] == fid), None)
        end = len(steps)
        for j in range(k + 1, len(steps)):
            s = steps[j]
            left = s["fid"] == fid and not (header["line"] <= s["line"] <= header["end"])
            if j == nxt or left or not (s["fid"] == fid or _frame_present(s, fid)):
                end = j
                break
        passes.append({"fid": fid, "start": k, "end": end, "restart": fresh.get(fid, True)})
        fresh[fid] = end != nxt
    return passes


def find_loops(index: CIndex, steps: list[dict]) -> list[dict]:
    headers = index.loops()
    found = []
    for header in headers:
        passes = _passes(header, steps)
        if not passes:
            continue
        function = index.function_at(header["line"])
        nested = any(o is not header and o["line"] < header["line"] and o["end"] >= header["end"] for o in headers)
        found.append({"line": header["line"], "node": header, "passes": passes,
                      "header": index.line_text(header["line"]).strip().rstrip("{").strip(),
                      "iterations": len(passes), "work": sum(p["end"] - p["start"] for p in passes),
                      "function": function["name"] if function else None, "nested": nested})
    found.sort(key=lambda lp: lp["line"])
    return found


# ------------------------------------------------------------------ working
def _bullet(step: dict, index: CIndex, printed: str) -> dict | None:
    if step["event"] == "exception":
        exc = step["exc"]
        where = f"{step['calc']}  " if step.get("calc") else ""
        return {"text": f"{where}✗ {exc['type']}: {exc['msg']}", "kind": "error"}
    header = index.headers.get(step["line"])
    code = index.clean_line(step["line"]).strip()
    if header and header["kind"] in ("for", "foreach") and step["event"] == "line" and step.get("branch") is False:
        return None       # "the loop ends" adds nothing to a row
    shown = printed.strip("\n").replace("\n", " ⏎ ")
    prints = bool(re.search(r"\b(printf|puts|putchar|cout|System\s*\.\s*out|console\s*\.\s*log)\b", code))
    if prints and not step.get("calls") and not step.get("calc"):
        return {"text": "prints: " + _short(shown or "(empty line)", 100), "kind": "out"} if (shown or step["event"] != "resume") else None
    text = step.get("calc")
    if step["event"] == "resume":
        if text:
            return {"text": "↳ " + text, "kind": "result"}
        return {"text": "prints: " + _short(shown, 100), "kind": "out"} if shown else None
    if not text:
        text = _short(step.get("note", "").replace("`", ""))
    kind = "cond" if header and header["kind"] in ("if", "while", "dowhile") else \
        "loop" if header else "return" if step["event"] == "return" and re.match(r"return\b", code) else "step"
    return {"text": _short(text, 150), "kind": kind}


def _depth(line: int, loop: dict | None, index: CIndex) -> int:
    """How many loops inside ``loop`` enclose this line."""
    if loop is None:
        return 0
    return sum(1 for h in index.loops() if h is not loop and loop["line"] < h["line"] <= loop["end"]
               and h["line"] < line <= h["end"])


def _bullets(steps: list[dict], start: int, end: int, fid: int, loop: dict | None, index: CIndex,
             stdout: str, inside_calls: bool = True) -> list[dict]:
    """The working for one row: its lines, each carrying under it what inner loops and called functions did."""
    out: list[dict] = []
    for k in range(start, end):
        step = steps[k]
        printed = stdout[(steps[k - 1]["out"] if k else 0):step["out"]]
        if step["fid"] != fid:
            stack = step["stack"]
            direct = len(stack) >= 2 and stack[-2].get("id") == fid and stack[-1].get("id") == step["fid"]
            if inside_calls and direct and out and not _constructor(step["func"]):
                inner = _bullet(step, index, printed)
                if inner is not None and not (step["event"] == "resume" and not step.get("calc")):
                    if inner["kind"] == "result":
                        inner["text"], inner["kind"] = inner["text"][2:], "step"
                    inner["line"] = step["line"]
                    out[-1]["sub"].append(inner)
            continue
        if k == start and loop is not None and loop["kind"] in ("for", "foreach") and step.get("branch"):
            continue      # this pass's loop variable is already a column of the row
        bullet = _bullet(step, index, printed)
        if bullet is None:
            continue
        bullet["line"] = step["line"]
        depth = _depth(step["line"], loop, index)
        siblings = out if (depth == 0 or not out) else out[-1]["sub"]
        previous = siblings[-1] if siblings else None
        if previous is not None and previous.get("line") == step["line"] and previous["kind"] != "more":
            if bullet["kind"] == "result":
                target, _, value = bullet["text"][2:].partition(" = ")
                same = previous["text"].startswith(target + " = ")
                previous["text"] = _short(previous["text"] + (" = " + value if same and value
                                                             else "  →  " + bullet["text"][2:]), 170)
                continue
            if bullet["text"].startswith(previous["text"]) and not previous.get("sub"):
                previous.update(text=bullet["text"], kind=bullet["kind"])
                continue
        if depth == 0 or not out:
            bullet["sub"] = []
            out.append(bullet)
        else:
            out[-1]["sub"].append(bullet)
    for bullet in out:
        if len(bullet["sub"]) > MAX_SUB:
            hidden = len(bullet["sub"]) - (MAX_SUB - 1)
            bullet["sub"] = bullet["sub"][: MAX_SUB - 3] + [_more(hidden, "steps")] + bullet["sub"][-2:]
    if len(out) > MAX_BULLETS:
        hidden = len(out) - (MAX_BULLETS - 1)
        out = out[: MAX_BULLETS - 4] + [_more(hidden, "lines")] + out[-3:]
    return out


# ------------------------------------------------------------------- tables
def _order(states: list[dict]) -> list[str]:
    order: list[str] = []
    for state in states:
        for name in state:
            if name not in order:
                order.append(name)
    return order


def loop_table(loop: dict, index: CIndex, steps: list[dict], stdout: str) -> dict:
    header = loop["node"]
    rows: list[dict] = []
    states: list[dict] = []
    instance = number = 0
    for p in loop["passes"]:
        fid = p["fid"]
        if p["restart"]:
            instance += 1
            number = 0
            before = None
            for k in range(p["start"] - 1, max(p["start"] - 6, -1), -1):
                before = _state(steps[k], fid)
                if before is not None:
                    break
            init = before if before is not None else (_state(steps[p["start"]], fid) or {})
            states.append(init)
            rows.append({"label": "0", "tag": "Init" if instance == 1 else f"Start {instance}",
                         "state": init, "previous": None, "restart": instance > 1,
                         "actions": [{"text": "Values when the loop is first reached.", "kind": "init", "sub": []}]})
        number += 1
        after = None
        for k in range(p["end"] - 1, p["start"] - 1, -1):
            after = _state(steps[k], fid)
            if after is not None:
                break
        state = after or {}
        # a for loop steps its counter before the next check: the row shows the value this pass worked with
        took = _state(steps[p["start"]], fid) or {}
        target = header.get("target") or _counter(header)
        if target and target in took and not _is_container(took[target]):
            state = {**state, target: took[target]}
        rows.append({"label": str(number), "state": state, "previous": states[-1], "restart": False,
                     "actions": _bullets(steps, p["start"], p["end"], fid, header, index, stdout)})
        states.append(state)

    changing = _changing(states)
    target = header.get("target") or _counter(header)
    keep = [n for n in _order(states) if n in changing or n == target]
    last = states[-1] if states else {}
    scalars = [n for n in keep if not _is_container(last.get(n, {}))]
    containers = [n for n in keep if _is_container(last.get(n, {}))]
    room = max(MAX_COLUMNS - len(containers), 3)
    columns = scalars[:room] + containers[: MAX_COLUMNS - min(len(scalars), room)]
    for row in rows:
        row["cells"] = _cells(row.pop("state"), row.pop("previous"), columns)
    body = "\n".join(index.clean_line(n) for n in range(header["line"], header["end"] + 1))
    fixed = {n: v for n, v in (states[0] if states else {}).items()
             if n not in changing and n != target and re.search(rf"\b{re.escape(n)}\b", body)}
    return {"mode": "loop", "loop_line": header["line"], "header": loop["header"],
            "columns": [{"name": n, "container": _is_container(last.get(n, {}))} for n in columns],
            "rows": _limit_rows(rows), "fixed": fixed, "scope": loop["function"],
            "caption": f"One row per pass of the loop on line {header['line']}: `{loop['header']}`. "
                       f"Each cell is the value after that pass; highlighted cells changed in it."}


def _counter(header: dict) -> str | None:
    """The variable a `for (int i = 0; i < n; i++)` loop counts with."""
    found = re.match(r"\s*([A-Za-z_]\w*)\s*(?:<=?|>=?|!=)", header.get("cond") or "")
    return found.group(1) if found and header["kind"] == "for" else None


def step_table(index: CIndex, steps: list[dict], stdout: str, entry: int, fold: bool) -> dict:
    """One row per executed line; with ``fold`` only the lines of the main function are rows and what a
    called function did is listed under the line that called it."""
    rows, states = [], []
    printed = ""
    for k, step in enumerate(steps):
        printed += stdout[(steps[k - 1]["out"] if k else 0):step["out"]]
        if _constructor(step["func"]):
            continue
        if fold and step["fid"] != entry:
            if rows:
                inner = _bullet(step, index, printed)
                if inner is not None and not (step["event"] == "resume" and not step.get("calc")):
                    if inner["kind"] == "result":
                        inner["text"], inner["kind"] = inner["text"][2:], "step"
                    printed = ""
                    rows[-1]["actions"][0]["sub"].append({**inner, "line": step["line"]})
            continue
        state = _seen(step)
        here, printed = printed, ""
        last = rows[-1] if rows else None
        if step["event"] == "resume" and last and last["line"] == step["line"] and last["fid"] == step["fid"]:
            done = _bullet(step, index, here)
            if done is not None:
                text = done["text"][2:] if done["kind"] == "result" else done["text"]
                if done["kind"] == "out":
                    last["actions"].append({**done, "sub": []})
                else:
                    last["actions"][0].update(text=text, kind="step")
            last["state"] = state
            states[-1] = state
            continue
        bullet = _bullet(step, index, here)
        if bullet is None and step["event"] == "resume":
            continue
        bullet = bullet or {"text": _short(step.get("note", "").replace("`", "")), "kind": "step"}
        if bullet["kind"] == "result":
            bullet.update(text=bullet["text"][2:], kind="step")
        bullet["sub"] = []
        where = "" if step["fid"] == entry else f" · {step['func']}()"
        rows.append({"label": str(len(rows) + 1), "tag": f"line {step['line']}{where}",
                     "code": index.line_text(step["line"]).strip(), "restart": False,
                     "line": step["line"], "fid": step["fid"],
                     "state": state, "previous": states[-1] if states else None, "actions": [bullet]})
        states.append(state)
    for row in rows:
        row.pop("line"), row.pop("fid")
        for action in row["actions"]:
            if len(action["sub"]) > MAX_SUB:
                hidden = len(action["sub"]) - (MAX_SUB - 1)
                action["sub"] = action["sub"][: MAX_SUB - 3] + [_more(hidden, "steps")] + action["sub"][-2:]
    last = states[-1] if states else {}
    columns = _order(states)[:MAX_COLUMNS]
    for row in rows:
        row["cells"] = _cells(row.pop("state"), row.pop("previous"), columns)
    return {"mode": "steps", "loop_line": None, "header": "every executed line",
            "columns": [{"name": n, "container": _is_container(last.get(n, {}))} for n in columns],
            "rows": _limit_rows(rows), "fixed": {}, "scope": None,
            "caption": ("One row per line of the main function, in the order the lines ran. What a called function "
                        "did is listed under the line that called it; each cell is the value after that line.")
            if fold else "One row per executed line, in the order the lines ran (a classic dry run)."}


def call_table(index: CIndex, steps: list[dict], stdout: str) -> dict:
    rows = []
    by_fid: dict[int, dict] = {}
    for k, step in enumerate(steps):
        if step.get("calls") and not _constructor(step["calls"]) and step["stack"] and "id" in step["stack"][-1]:
            top = step["stack"][-1]
            args = ", ".join(f"{n}={_short(v['r'], 40)}" for n, v in _data(top["locals"]).items() if n != "this")
            row = {"label": str(len(rows) + 1), "restart": False, "fid": top["id"], "first": k + 1,
                   "indent": max(step["depth"] - 2, 0),
                   "cells": {"call": {"value": {"t": "str", "r": f"{step['calls']}({args})"}, "changed": False},
                             "depth": {"value": {"t": "int", "r": str(max(step["depth"] - 1, 1))}, "changed": False}}}
            rows.append(row)
            by_fid[top["id"]] = row
        if step["event"] == "return" and step["fid"] in by_fid:
            row = by_fid[step["fid"]]
            row["cells"]["returns"] = {"value": step.get("ret") or {"t": "NoneType", "r": "nothing"}, "changed": True}
            row["last"] = k + 1
    for row in rows:
        row["actions"] = _bullets(steps, row.pop("first"), row.pop("last", len(steps)), row.pop("fid"),
                                  None, index, stdout, inside_calls=False)
    names = [s["calls"] for s in steps if s.get("calls")]
    busiest = max(set(names), key=names.count) if names else None
    return {"mode": "calls", "loop_line": None, "header": "function calls",
            "columns": [{"name": "call", "container": False}, {"name": "depth", "container": False},
                        {"name": "returns", "container": False}],
            "rows": _limit_rows(rows), "fixed": {}, "scope": busiest,
            "caption": "One row per function call, in the order the calls were made. Depth is how many "
                       "calls were waiting on the call stack."}


# ---------------------------------------------------------------- variables
def _opaque(value: dict) -> bool:
    """A helper object with nothing to show inside (a Scanner, an open file, a stream)."""
    return value.get("t") in ("file", "unknown") or (
        "items" not in value and "entries" not in value and "attrs" not in value
        and str(value.get("r", "")).startswith("<"))


def _role(name: str, value: dict, history: list[str], fixed: bool, was_input: bool, param: bool, counter: bool,
          reborn: bool = False, item: bool = False) -> str:
    held = structures.kind_of(value)
    if held:
        return held[0]
    if value.get("t") == "dict":
        return "dictionary"
    if value.get("t") == "set":
        return "set"
    if value.get("t") in ("list", "tuple"):
        return "list"
    if value.get("t") == "object":
        return "object"
    if item:
        return "current item"
    if was_input:
        return "input"
    if param:
        return "parameter"
    if counter:
        return "counter"
    if reborn:
        return "temporary"       # declared inside a loop body: made afresh on every pass
    if value.get("t") == "bool" or (len(set(history)) == 2 and set(history) <= {"0", "1", "true", "false"} and len(history) <= 3):
        return "flag"
    if fixed or len(history) <= 1:
        return "fixed value"
    numbers = []
    for text in history:
        try:
            numbers.append(float(text))
        except ValueError:
            numbers = []
            break
    if len(numbers) >= 3:
        gaps = {round(b - a, 9) for a, b in zip(numbers, numbers[1:])}
        if len(gaps) == 1 and abs(next(iter(gaps))) == 1:
            return "counter"
        if all(b >= a for a, b in zip(numbers, numbers[1:])) or all(b <= a for a, b in zip(numbers, numbers[1:])):
            return "accumulator"
    return "variable"


def describe_variables(names: list[str], final: dict, steps: list[dict], fixed: set[str], counters: set[str],
                       card: concepts.Card | None, inputs: set[str], params: set[str],
                       items: set[str] = frozenset()) -> list[dict]:
    histories: dict[str, list[str]] = {}
    born: dict[str, int] = {}
    for step in steps:
        for ch in step["changes"]:
            if ch["kind"] == "new":
                born[ch["name"]] = born.get(ch["name"], 0) + 1
            if ch["kind"] in ("new", "upd") and ch["after"] not in ("?",):
                histories.setdefault(ch["name"], []).append(ch["after"])
    described = []
    for name in names:
        value = final.get(name)
        if value is None or value.get("t") in ("function", "class", "module") or name in ("this", "args", "argv", "argc") \
                or _opaque(value):
            continue
        role = _role(name, value, histories.get(name, []), name in fixed, name in inputs, name in params,
                     name in counters, born.get(name, 0) > 1, name in items)
        plain = ROLE_TEXT.get(role, ROLE_TEXT["variable"])
        held = structures.kind_of(value)
        if held and held[1]:
            plain = f"an object that holds a {held[0]} in its `.{held[1]}` member"
        hint = None if held or role in ("input", "parameter", "current item") else \
            concepts.name_hint(name, card, "int" if value.get("t") == "int" else value.get("t"))
        if name in fixed and _is_container(value):
            plain = "data the program starts with; it is only read"
        described.append({"name": name, "role": role, "meaning": hint or plain, "how": plain if hint else None,
                          "type": value.get("cls") or value.get("t")})
    return described


# -------------------------------------------------------------------- sheet
def _walkthrough(index: CIndex, steps: list[dict], limit: int = 10) -> list[str]:
    """The program in the order its lines first ran: one sentence per line, taken from the first time it ran."""
    seen: set[int] = set()
    lines = []
    for step in steps:
        if step["line"] in seen or step["event"] == "resume" or _constructor(step["func"]):
            continue
        if step.get("calls") == "main" and step["fid"] == 0:
            continue          # the runtime starting main() is not a line of the program
        seen.add(step["line"])
        note = step.get("note", "")
        if note:
            lines.append(f"**Line {step['line']}** {note}")
        if len(lines) >= limit:
            break
    return lines


def _title(index: CIndex, language: str, loops: list[dict], recursion: bool, built: list[dict]) -> str:
    if built:
        kind = built[0]["kind"]
        return f"Building a {kind}" if not kind[0] in "aeiou" else f"Building an {kind}"
    if recursion:
        return "Recursive function calls"
    if loops:
        return f"A {LANGUAGE_NAME.get(language, language)} program with a loop"
    return f"{LANGUAGE_NAME.get(language, language)} program trace"


def build_generic_sheet(code: str, language: str, stdin: str = "", rows: str = "auto",
                        files: dict[str, str] | None = None, filename: str | None = None) -> dict:
    """Assemble the study sheet of a C, C++, Java or JavaScript program. ``rows`` as in sheet.build_sheet."""
    trace = trace_any(language, code, stdin, files=files, filename=filename)
    if trace is None:
        return {"ok": False, "reason": "language",
                "message": f"{LANGUAGE_NAME.get(language, language)} cannot be traced step by step on this computer, "
                           "so there is no run to build a sheet from."}
    error = trace["error"]
    if trace["status"] == "compile_error":
        where = f" (line {error['line']})" if error and error.get("line") else ""
        return {"ok": False, "reason": "syntax",
                "message": f"The program does not compile{where}: {error['message'] if error else ''}"}
    steps = trace["steps"]
    if not steps:
        detail = f" {error['message']}" if error else ""
        return {"ok": False, "reason": "empty", "message": "The program did not execute any line." + detail}

    index = CIndex(code, language)
    entry = steps[0]["fid"]
    seen_last: dict[str, dict] = {}
    for step in steps:
        for frame in step["stack"]:
            seen_last.update(_data(frame.get("locals", {})))
    final_vars = trace.get("final_vars") or {}
    everything = {**final_vars, **{k: v for k, v in seen_last.items() if k not in final_vars}}
    everything = {k: v for k, v in everything.items() if k != "this"}
    built = structures.find(everything)
    card = detect_card(index, steps) or (concepts.card_for_structure(built[0]["kind"]) if built else None)

    loops = find_loops(index, steps)
    has_calls = any(s.get("calls") and not _constructor(s["calls"]) for s in steps)

    def repeats(step: dict) -> bool:
        names = [f.get("func") for f in step["stack"] if f.get("func") != "<module>" and not _constructor(f.get("func"))]
        return len(names) != len(set(names))
    recursion = any(repeats(s) for s in steps)
    chosen = max(loops, key=lambda lp: (lp["work"], -lp["line"])) if loops else None
    main_lines = sum(1 for s in steps if s["fid"] == entry and s["event"] == "line")
    fold = rows != "steps" and main_lines >= 2
    mode = "loop" if chosen else "calls" if recursion else "steps"
    if chosen and chosen["function"]:
        recursive = {f.get("func") for s in steps if repeats(s) for f in s["stack"]}
        if any(name and name.split("::")[-1].split(".")[-1] == chosen["function"] for name in recursive):
            mode = "calls"       # a loop inside a recursive function belongs to many calls at once
    if rows == "steps":
        mode = "steps"
    elif rows == "calls" and has_calls:
        mode = "calls"
    elif rows.startswith("loop:"):
        wanted = next((lp for lp in loops if str(lp["line"]) == rows[5:]), None)
        if wanted:
            mode, chosen = "loop", wanted
    stdout = trace["stdout"]
    if mode == "loop":
        table = loop_table(chosen, index, steps, stdout)
    elif mode == "calls":
        table = call_table(index, steps, stdout)
    else:
        table = step_table(index, steps, stdout, entry, fold)
    table.pop("scope")
    fixed_values = table.pop("fixed")

    # variables: the columns of the table first, then the fixed data, then everything else the run used
    column_names = [c["name"] for c in table["columns"]] if mode != "calls" else []
    part_of = {}
    for item in built:
        for name, value in everything.items():
            if name != item["variable"] and "attrs" in value and structures._inside(value, item["value"]):
                part_of.setdefault(name, (item["kind"], item["name"]))
    if mode == "steps":
        table["columns"] = [c for c in table["columns"] if c["name"] not in part_of]
        for row in table["rows"]:
            for name in part_of:
                row.get("cells", {}).pop(name, None)
        column_names = [c["name"] for c in table["columns"]]
    order = column_names + [n for n in fixed_values if n not in column_names] + \
        [n for n in everything if n not in column_names and n not in fixed_values]
    counters = {c for c in (_counter(lp["node"]) for lp in loops) if c}
    items = {h["target"] for h in index.headers.values() if h["kind"] == "foreach" and h["target"]}
    input_lines = {s["line"] for k, s in enumerate(steps) if s["inp"] > (steps[k - 1]["inp"] if k else 0)}
    inputs = {ch["name"] for s in steps if s["line"] in input_lines for ch in s["changes"] if ch["kind"] in ("new", "upd")}
    params = {ch["name"] for s in steps for ch in s["changes"] if ch["kind"] == "param"}
    variables = []
    for entry_ in describe_variables([n for n in order if n not in part_of][:16], everything, steps,
                                     set(fixed_values), counters, card, inputs, params, items):
        variables.append(entry_)
    for name, (kind, owner) in list(part_of.items())[:4]:
        value = everything[name]
        variables.append({"name": name, "role": "node", "meaning": f"one node of the {kind} that `{owner}` holds",
                          "how": None, "type": value.get("cls") or value.get("t")})

    if card:
        how, notes = _adapted(card.how, language), _adapted(card.notes, language)
        if card.complexity and not PYTHON_ONLY.search(card.complexity):
            notes.append(card.complexity)
    else:
        how, notes = _walkthrough(index, steps), []
    if mode == "loop":
        made = next(lp["iterations"] for lp in loops if lp["line"] == table["loop_line"])
        notes.append(f"In this run the loop on line {table['loop_line']} made {made} pass(es) "
                     f"and the whole program executed {len(steps)} steps.")
    else:
        notes.append(f"The whole program executed {len(steps)} steps in this run.")
    if any(v.get("r") == "?" for v in everything.values() if "r" in v):
        notes.append("A `?` is a variable that was declared but never given a value: reading it would give leftover memory.")
    for warning in (trace.get("diagnostics") or [])[:3]:
        if warning.get("line") and len(notes) < 9:
            notes.append(f"Line {warning['line']}: the compiler warns - {warning['message']}")
    for item in built[:2]:
        if len(notes) < 9:
            notes.append(f"`{item['name']}` is a {item['kind']}: {item['facts'][0]}")

    fixed_values = {n: v for n, v in fixed_values.items() if not _opaque(v)}
    fixed = [{"name": n, "value": v} for n, v in list(fixed_values.items())[:8]]
    starting = [{"name": n, "value": _short(v["r"], 90), "line": None}
                for n, v in (_state(steps[0], entry) or {}).items() if v.get("r") not in ("?", None)][:6]
    return {
        "ok": True,
        "title": card.name if card else _title(index, language, loops, recursion, built),
        "idea": re.sub(r"\bNone\b", NULL_WORD.get(language, "null"), card.idea) if card else None,
        "recognised": bool(card),
        "status": trace["status"],
        "error": error and {"type": error["type"], "message": error["message"], "line": error.get("line"),
                            "friendly": error.get("friendly", "")},
        "code": code,
        "language": language,
        "inputs": _inputs(trace),
        "fixed": fixed,
        "marks": _endpoints(fixed_values),
        "variables": variables,
        "structures": [{"name": s["name"], "variable": s["variable"], "kind": s["kind"], "value": s["value"],
                        "facts": [re.sub(r"\bNone\b", NULL_WORD.get(language, "null"), f) for f in s["facts"]]}
                       for s in built if s["variable"] not in fixed_values],
        "unknown": [],
        "starting": starting,
        "unknown_values": {},
        "teacher": None,
        "learned_card": None,
        "table": table,
        "loops": [{"line": lp["line"], "header": lp["header"], "iterations": lp["iterations"],
                   "function": lp["function"], "nested": lp["nested"]} for lp in loops],
        "has_calls": has_calls,
        "output": _result_output(trace)[-1500:],
        "steps": len(steps),
        "how": how,
        "notes": notes,
    }
