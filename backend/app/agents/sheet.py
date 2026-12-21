"""Study sheet: a one-page trace table for a program, built from its real execution.

The sheet is the kind of worked example a teacher draws on the board:

* the input and the fixed data the run started from,
* what each variable is for,
* a **trace table** with one row per pass of the main loop - the values of the
  important variables after that pass, and the calculations that produced them,
* the final output, how the program works, and what to remember.

Every number in the table is read from the recorded trace.  Nothing is
predicted from the source text.
"""
from __future__ import annotations

import ast
import re

from ..analyzer.issues import walk_scope
from ..analyzer.source import LOOP_NODES, SourceIndex
from ..analyzer.static import analyze
from ..execution.trace import _sig, focus_locals, trace_program
from . import concepts, learning, structures, tutor

MAX_ROWS = 34
MAX_COLUMNS = 8
MAX_BULLETS = 14      # top-level lines of working per row
MAX_SUB = 12          # steps shown inside one inner-loop pass
MAX_INNER_PASSES = 4  # inner-loop passes written out per row before they are summarised
HIDDEN_TYPES = ("function", "class", "module")
ELLIPSIS = "…"

ROLE_TEXT = {
    "priority queue": "a list kept in heap order: the smallest item is always taken out first",
    "queue": "first in, first out: items leave in the order they arrived",
    "stack": "last in, first out: the newest item leaves first",
    "set": "a collection with no duplicates; checking whether something is in it is fast",
    "dictionary": "looks up a value by its key",
    "list": "collects items one by one",
    "counter": "steps through values one at a time",
    "current item": "holds the item being handled in this pass",
    "flag": "a yes/no marker that flips when something happens",
    "best so far": "is replaced whenever a better value turns up",
    "accumulator": "builds the result up a little more on every pass",
    "input": "a value read from the user",
    "parameter": "the value handed to the function for this call",
    "walker": "moves from one item to the next, following the links between them",
    "object": "an object: its data lives in its attributes",
    "linked list": "nodes joined one after another; each node points to the next",
    "binary search tree": "smaller keys in the left subtree, larger keys in the right",
    "binary tree": "every node has at most two children",
    "tree": "every node keeps a collection of its children",
    "graph": "nodes joined by edges; each node is stored with the nodes it connects to",
    "weighted graph": "nodes joined by edges that each carry a cost",
    "grid": "rows of items, reached with two indexes: row, then column",
    "graph of objects": "objects that point at one another",
    "node": "one node of the structure",
    "fixed value": "set once and only read afterwards",
    "temporary": "worked out for one step and used straight away",
    "variable": "holds a value that changes during the run",
}


# ------------------------------------------------------------------ helpers
def _frame_locals(step: dict, fid: int) -> dict | None:
    for frame in step["stack"]:
        if frame.get("id") == fid:
            return frame["locals"]
    return None


def _frame_present(step: dict, fid: int) -> bool:
    return any(frame.get("id") == fid or "elided" in frame for frame in step["stack"])


def _data(local_vars: dict) -> dict:
    return {k: v for k, v in local_vars.items() if v.get("t") not in HIDDEN_TYPES}


def _is_container(value: dict) -> bool:
    return "items" in value or "entries" in value or "attrs" in value


def _stores(node: ast.AST) -> set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}


def _short(text: str, limit: int = 120) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + ELLIPSIS


def _more(count: int, what: str) -> dict:
    return {"text": f"{ELLIPSIS} {count} more {what}", "kind": "more", "sub": []}


# -------------------------------------------------------------------- loops
def loop_iterations(node: ast.AST, steps: list[dict]) -> list[dict]:
    """Every executed pass of ``node``: {fid, start, end, restart} (end is exclusive)."""
    headers = [k for k, s in enumerate(steps) if s["line"] == node.lineno and s["event"] == "line"]
    fresh: dict[int, bool] = {}
    passes = []
    for pos, k in enumerate(headers):
        fid = steps[k]["fid"]
        if not steps[k].get("branch"):  # the loop was left here (or the trace was cut off)
            fresh[fid] = True
            continue
        nxt = next((h for h in headers[pos + 1:] if steps[h]["fid"] == fid), None)
        end = len(steps)
        for j in range(k + 1, len(steps)):
            s = steps[j]
            left_loop = s["fid"] == fid and not (node.lineno <= s["line"] <= node.end_lineno)
            if j == nxt or left_loop or not (s["fid"] == fid or _frame_present(s, fid)):
                end = j
                break
        passes.append({"fid": fid, "start": k, "end": end, "restart": fresh.get(fid, True)})
        fresh[fid] = end != nxt  # left through break / return: the next pass starts the loop afresh
    return passes


def find_loops(index: SourceIndex, steps: list[dict]) -> list[dict]:
    found = []
    for node in ast.walk(index.tree):
        if not isinstance(node, LOOP_NODES):
            continue
        passes = loop_iterations(node, steps)
        if not passes:
            continue
        fn = index.enclosing_function(node)
        found.append({"line": node.lineno, "node": node, "passes": passes,
                      "header": index.line_text(node.lineno).strip().rstrip(":"),
                      "iterations": len(passes), "work": sum(p["end"] - p["start"] for p in passes),
                      "function": fn.name if fn else None,
                      "nested": any(isinstance(a, LOOP_NODES) for a in index.ancestors(node))})
    found.sort(key=lambda lp: lp["line"])
    return found


def main_loop(loops: list[dict]) -> dict | None:
    """The loop that does the most work; an outer loop wins over the loops inside it."""
    return max(loops, key=lambda lp: (lp["work"], -lp["line"])) if loops else None


# ------------------------------------------------------------------ working
def _depth(stmt: ast.AST | None, loop: ast.AST | None, index: SourceIndex) -> int:
    """How many inner loops (inside ``loop``) enclose the statement."""
    if stmt is None or loop is None:
        return 0
    depth = 0
    for anc in index.ancestors(stmt):
        if anc is loop:
            break
        if isinstance(anc, LOOP_NODES):
            depth += 1
    return depth


def _bullet(step: dict, stmt: ast.AST | None, printed: str) -> dict | None:
    if step["event"] == "exception":
        exc = step["exc"]
        where = f"{step['calc']}  " if step.get("calc") else ""
        return {"text": f"{where}✗ {exc['type']}: {exc['msg']}", "kind": "error"}
    if isinstance(stmt, (ast.FunctionDef, ast.ClassDef, ast.Pass, ast.Import, ast.ImportFrom)):
        return None
    if isinstance(stmt, ast.For) and step["event"] == "line" and step.get("branch") is False:
        return None  # "no more items" adds nothing to a row
    if step["event"] == "return" and isinstance(stmt, (ast.For, ast.While, ast.If)) and step.get("branch") is False:
        # the loop (or test) was the last thing in the function, so finishing it ends the call
        why = "no more items" if isinstance(stmt, ast.For) else (step.get("calc") or "the test is false")
        result = (step.get("ret") or {}).get("r", "None")
        return {"text": _short(f"{why}, so the function returns {result}", 150), "kind": "return"}
    is_print = (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)
                and isinstance(stmt.value.func, ast.Name) and stmt.value.func.id == "print")
    if is_print and step["event"] == "resume" and printed.strip():
        return {"text": "prints: " + _short(printed.strip("\n").replace("\n", " ⏎ "), 100), "kind": "out"}
    if is_print and step["event"] != "resume" and not step.get("calls"):
        shown = printed.strip("\n").replace("\n", " ⏎ ") or "(empty line)"
        return {"text": "prints: " + _short(shown, 100), "kind": "out"}
    text = step.get("calc")
    if step["event"] == "resume":
        return {"text": "↳ " + text, "kind": "result"} if text else None
    if not text:
        text = _short(step.get("note", "").replace("`", ""))
    kind = "cond" if isinstance(stmt, (ast.If, ast.While)) else \
        "loop" if isinstance(stmt, ast.For) else         "return" if step["event"] == "return" and isinstance(stmt, ast.Return) else "step"
    return {"text": _short(text, 150), "kind": kind}


def _inner_bullet(step: dict, stmt: ast.AST | None, printed: str) -> dict | None:
    """One step of a called function, as a line under the call that started it."""
    if step["event"] == "resume" and not step.get("calc"):
        return None
    if isinstance(stmt, ast.While) and isinstance(stmt.test, ast.Constant):
        return None  # `while True` says nothing
    if isinstance(stmt, ast.Return) and stmt.value is None:
        return None
    bullet = _bullet(step, stmt, printed)
    if bullet is None:
        return None
    if bullet["kind"] == "result":
        bullet["text"], bullet["kind"] = bullet["text"][2:], "step"
    return bullet


def _bullets(steps: list[dict], start: int, end: int, fid: int, loop: ast.AST | None,
             index: SourceIndex, stdout: str, inside_calls: bool = True) -> list[dict]:
    """The working for one row: top-level lines, each carrying the inner-loop steps under it."""
    out: list[dict] = []
    for k in range(start, end):
        step = steps[k]
        if step["fid"] != fid:
            # What happened inside a function this row called is its working too: the comparisons
            # made by `tree.insert(k)` explain the row better than the call itself.
            stack = step["stack"]
            direct = len(stack) >= 2 and stack[-2].get("id") == fid and stack[-1].get("id") == step["fid"]
            if inside_calls and direct and out and step["func"] != "__init__":
                inner = _inner_bullet(step, index.stmt_at.get(step["line"]),
                                      stdout[(steps[k - 1]["out"] if k else 0):step["out"]])
                if inner is not None:
                    inner["line"] = step["line"]
                    out[-1]["sub"].append(inner)
            continue
        stmt = index.stmt_at.get(step["line"])
        if k == start and isinstance(loop, ast.For) and step.get("branch"):
            continue  # the loop variable of this pass is already a column of the row
        printed = stdout[(steps[k - 1]["out"] if k else 0):step["out"]]
        bullet = _bullet(step, stmt, printed)
        if bullet is None:
            continue
        bullet["line"] = step["line"]
        siblings = out if (_depth(stmt, loop, index) == 0 or not out) else out[-1]["sub"]
        previous = siblings[-1] if siblings else None
        if previous is not None and previous.get("line") == step["line"] and previous["kind"] != "more":
            if bullet["kind"] == "result":  # the line that made the call now has its answer
                target, _, value = bullet["text"][2:].partition(" = ")
                same = previous["text"].startswith(target + " = ")
                previous["text"] = _short(previous["text"] + (" = " + value if same and value
                                                             else "  \u2192  " + bullet["text"][2:]), 170)
                continue
            if bullet["text"].startswith(previous["text"]) and not previous.get("sub"):
                previous.update(text=bullet["text"], kind=bullet["kind"])  # `return n * f(n - 1)` then `... = 6`
                continue
        if _depth(stmt, loop, index) == 0 or not out:
            bullet["sub"] = []
            bullet["inner"] = isinstance(stmt, LOOP_NODES) and stmt is not loop  # header of an inner loop
            out.append(bullet)
        else:
            out[-1]["sub"].append(bullet)

    # an inner loop that runs many times in one row: write out the first passes, summarise the rest
    compact: list[dict] = []
    run_line, run_count = None, 0
    held: list[dict] = []

    def flush() -> None:
        if len(held) == 1:
            compact.extend(held)
        elif held:
            compact.append(_more(len(held), "passes of the inner loop"))
        held.clear()

    for bullet in out:
        if bullet.pop("inner", False):
            run_count = run_count + 1 if bullet["line"] == run_line else 1
            run_line = bullet["line"]
            if run_count > MAX_INNER_PASSES:
                held.append(bullet)
                continue
        else:
            flush()
            run_line, run_count = None, 0
        compact.append(bullet)
    flush()
    for bullet in compact:
        if len(bullet["sub"]) > MAX_SUB:
            hidden = len(bullet["sub"]) - (MAX_SUB - 1)
            bullet["sub"] = bullet["sub"][: MAX_SUB - 3] + [_more(hidden, "steps")] + bullet["sub"][-2:]
    if len(compact) > MAX_BULLETS:
        hidden = len(compact) - (MAX_BULLETS - 1)
        compact = compact[: MAX_BULLETS - 4] + [_more(hidden, "lines")] + compact[-3:]
    return compact


def _pass_values(steps: list[dict], start: int, end: int, fid: int, loop: ast.AST,
                 index: SourceIndex) -> dict:
    """Value each variable was given by the loop body itself in this pass.

    A variable such as the node just taken from the queue may be reused by an
    inner loop later in the same pass; the row should show what the pass took,
    not what the inner loop left behind.
    """
    values: dict[str, dict] = {}
    for k in range(start, end):
        step = steps[k]
        if step["fid"] != fid or _depth(index.stmt_at.get(step["line"]), loop, index) != 0:
            continue
        local_vars = _frame_locals(step, fid) or {}
        for ch in step["changes"]:
            if ch["fid"] == fid and ch["kind"] in ("new", "upd") and ch["name"] in local_vars:
                values[ch["name"]] = local_vars[ch["name"]]
    return values


# ------------------------------------------------------------------- tables
def _changing(states: list[dict]) -> set[str]:
    names = set()
    for before, after in zip(states, states[1:]):
        names |= {n for n, v in after.items() if n not in before or _sig(before[n]) != _sig(v)}
    return names


def _columns(loop: ast.AST, index: SourceIndex, states: list[dict]) -> list[str]:
    scope = index.enclosing_function(loop) or index.tree
    nested = [n for n in ast.walk(loop) if isinstance(n, LOOP_NODES) and n is not loop]
    inner = set().union(*[_stores(n) for n in nested]) if nested else set()
    in_nested = {id(x) for n in nested for x in ast.walk(n)}
    elsewhere = {n.id for n in walk_scope(scope) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
                 and id(n) not in in_nested}
    temporaries = inner - elsewhere  # bound only inside inner loops: shown in the working, not as columns

    order: list[str] = []
    for state in states:
        for name in state:
            if name not in order:
                order.append(name)
    changing = _changing(states)
    targets = _stores(loop.target) if isinstance(loop, ast.For) else set()
    keep = [n for n in order if (n in changing or n in targets) and n not in temporaries and n != "_"]
    last = states[-1] if states else {}
    scalars = [n for n in keep if not _is_container(last.get(n, {}))]
    containers = [n for n in keep if _is_container(last.get(n, {}))]
    room = max(MAX_COLUMNS - len(containers), 3)
    return scalars[:room] + containers[: MAX_COLUMNS - min(len(scalars), room)]


def _cells(state: dict, previous: dict | None, columns: list[str]) -> dict:
    cells = {}
    for name in columns:
        value = state.get(name)
        if value is None:
            continue
        changed = previous is not None and (name not in previous or _sig(previous[name]) != _sig(value))
        cells[name] = {"value": value, "changed": changed}
    return cells


def _limit_rows(rows: list[dict]) -> list[dict]:
    if len(rows) <= MAX_ROWS:
        return rows
    head, tail = MAX_ROWS - 8, 7
    return rows[:head] + [{"gap": len(rows) - head - tail}] + rows[-tail:]


def loop_table(loop: dict, index: SourceIndex, steps: list[dict], stdout: str) -> dict:
    node = loop["node"]
    rows: list[dict] = []
    states: list[dict] = []
    instance = number = 0
    scope = index.enclosing_function(node) or index.tree
    taken: dict[str, bool] = {}

    def is_taken(name: str) -> bool:
        """Is this the item a pass takes to work on (popped from a queue, or a loop variable)?"""
        if name not in taken:
            facts = _facts(name, scope)
            taken[name] = bool(facts.get("from_pop") or facts.get("for_each") or facts.get("for_range"))
        return taken[name]
    for p in loop["passes"]:
        fid = p["fid"]
        if p["restart"]:
            instance += 1
            number = 0
            before = None
            for k in range(p["start"] - 1, max(p["start"] - 6, -1), -1):
                before = _frame_locals(steps[k], fid)
                if before is not None:
                    break
            init = _data(before if before is not None else (_frame_locals(steps[p["start"]], fid) or {}))
            states.append(init)
            rows.append({"label": "0", "tag": "Init" if instance == 1 else f"Start {instance}",
                         "state": init, "previous": None, "restart": instance > 1,
                         "actions": [{"text": "Values when the loop is first reached.", "kind": "init", "sub": []}]})
        number += 1
        after = None
        for k in range(p["end"] - 1, p["start"] - 1, -1):
            after = _frame_locals(steps[k], fid)
            if after is not None:
                break
        state = _data(after or {})
        for name, value in _pass_values(steps, p["start"], p["end"], fid, node, index).items():
            if name in state and not _is_container(value) and is_taken(name):
                state[name] = value
        rows.append({"label": str(number), "state": state, "previous": states[-1], "restart": False,
                     "actions": _bullets(steps, p["start"], p["end"], fid, node, index, stdout)})
        states.append(state)

    columns = _columns(node, index, states)
    for row in rows:
        row["cells"] = _cells(row.pop("state"), row.pop("previous"), columns)
    changing = _changing(states)
    inside = index.enclosing_function(node) or node
    read = {n.id for n in ast.walk(inside) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
    written = _stores(node)
    fixed = {n: v for n, v in (states[0] if states else {}).items()
             if n not in changing and n not in written and n != "_"
             and (n in read or re.search(r"start|source|goal|target", n.lower()))}
    last = states[-1] if states else {}
    return {"mode": "loop", "loop_line": node.lineno, "header": loop["header"],
            "columns": [{"name": n, "container": _is_container(last.get(n, {}))} for n in columns],
            "rows": _limit_rows(rows), "fixed": fixed, "scope": index.enclosing_function(node),
            "caption": f"One row per pass of the loop on line {node.lineno}: `{loop['header']}`. "
                       f"Each cell is the value after that pass; highlighted cells changed in it."}


def _visible(step: dict) -> dict:
    """What a learner can see at a step: the program's own variables plus those of the running function.

    A local that is the very object a global already names (`self` inside `g.add_edge(...)`) is left
    out, so the structure appears once, in the column of the variable the program created it under.
    """
    stack = step["stack"]
    module = next((_data(f.get("locals", {})) for f in stack if f.get("id") == 0), {})
    if step["fid"] == 0:
        return dict(module)
    owned = {v.get("id") for v in module.values() if v.get("id") is not None}
    state = dict(module)
    for name, value in _data(focus_locals(step)).items():
        if value.get("id") in owned and name not in module:
            continue
        state[name] = value
    return state


def step_table(index: SourceIndex, steps: list[dict], stdout: str, fold: bool = False) -> dict:
    """One row per executed line. With ``fold`` the rows are the lines of the main program only, and
    what a called function did is listed under the line that called it."""
    rows, states = [], []
    printed = ""
    for k, step in enumerate(steps):
        printed += stdout[(steps[k - 1]["out"] if k else 0):step["out"]]
        if step["func"] == "__init__":
            continue  # what a constructor does is seen in the object it hands back
        if fold and step["fid"] == 0 and step["event"] == "line" and isinstance(
                index.stmt_at.get(step["line"]), (ast.FunctionDef, ast.ClassDef, ast.Import, ast.ImportFrom)):
            continue  # a definition or an import does nothing a learner can watch
        if fold and step["fid"] != 0:
            if rows:
                inner = _inner_bullet(step, index.stmt_at.get(step["line"]), printed)
                if inner is not None:
                    printed = ""
                    rows[-1]["actions"][0]["sub"].append({**inner, "line": step["line"]})
            continue
        state = _visible(step)
        stmt = index.stmt_at.get(step["line"])
        here, printed = printed, ""
        last = rows[-1] if rows else None
        if step["event"] == "resume" and last and last["line"] == step["line"] and last["fid"] == step["fid"]:
            # the line that made a call is completed by the call's return: one row, not two
            done = _bullet(step, stmt, here)
            if done is not None:
                text = done["text"][2:] if done["kind"] == "result" else done["text"]
                if done["kind"] == "out":
                    last["actions"].append({**done, "sub": []})
                else:
                    last["actions"][0].update(text=text, kind="step")
            last["state"] = state
            states[-1] = state
            continue
        bullet = _bullet(step, stmt, here)
        if bullet is None and step["event"] == "resume":
            continue  # "back in the caller" with nothing new to show
        bullet = bullet or {"text": _short(step.get("note", "").replace("`", "")), "kind": "step"}
        if bullet["kind"] == "result":
            bullet.update(text=bullet["text"][2:], kind="step")
        bullet["sub"] = []
        where = "" if step["func"] == "<module>" else f" · {step['func']}()"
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
    order: list[str] = []
    for state in states:
        for name in state:
            if name not in order:
                order.append(name)
    last = states[-1] if states else {}
    columns = order[:MAX_COLUMNS]
    for row in rows:
        row["cells"] = _cells(row.pop("state"), row.pop("previous"), columns)
    return {"mode": "steps", "loop_line": None, "header": "every executed line",
            "columns": [{"name": n, "container": _is_container(last.get(n, {}))} for n in columns],
            "rows": _limit_rows(rows), "fixed": {}, "scope": None,
            "caption": ("One row per line of the main program, in the order the lines ran. What a function did "
                        "is listed under the line that called it; each cell is the value after that line.")
            if fold else "One row per executed line, in the order the lines ran (a classic dry run)."}


def call_table(index: SourceIndex, steps: list[dict], stdout: str) -> dict:
    rows = []
    by_fid: dict[int, dict] = {}
    for k, step in enumerate(steps):
        if step.get("calls") and step["calls"] != "__init__" and step["stack"] and "id" in step["stack"][-1]:
            top = step["stack"][-1]
            args = ", ".join(f"{n}={_short(v['r'], 40)}" for n, v in _data(top["locals"]).items() if n != "self")
            row = {"label": str(len(rows) + 1), "restart": False, "fid": top["id"], "first": k + 1,
                   "indent": max(step["depth"] - 1, 0),
                   "cells": {"call": {"value": {"t": "str", "r": f"{step['calls']}({args})"}, "changed": False},
                             "depth": {"value": {"t": "int", "r": str(step["depth"])}, "changed": False}}}
            rows.append(row)
            by_fid[top["id"]] = row
        if step["event"] == "return" and step["fid"] in by_fid:
            row = by_fid[step["fid"]]
            row["cells"]["returns"] = {"value": step.get("ret") or {"t": "NoneType", "r": "None"}, "changed": True}
            row["last"] = k + 1
    for row in rows:
        # every call has a row of its own here, so a row does not repeat what its callee did
        row["actions"] = _bullets(steps, row.pop("first"), row.pop("last", len(steps)), row.pop("fid"),
                                  None, index, stdout, inside_calls=False)
    # the variables worth explaining are those of the function that was called most
    names = [s["calls"] for s in steps if s.get("calls")]
    busiest = max(set(names), key=names.count) if names else None
    scope = next((n for n in ast.walk(index.tree)
                  if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == busiest), None)
    return {"mode": "calls", "loop_line": None, "header": "function calls",
            "columns": [{"name": "call", "container": False}, {"name": "depth", "container": False},
                        {"name": "returns", "container": False}],
            "rows": _limit_rows(rows), "fixed": {}, "scope": scope,
            "caption": "One row per function call, in the order the calls were made. Depth is how many "
                       "calls were waiting on the call stack."}


# ---------------------------------------------------------------- variables
def _facts(name: str, scope: ast.AST) -> dict:
    facts: dict = {"methods": set(), "stores": 0}
    guarded = [n for n in ast.walk(scope) if isinstance(n, ast.If)
               and any(isinstance(x, ast.Name) and x.id == name for x in ast.walk(n.test))]
    for node in ast.walk(scope):
        if isinstance(node, ast.For):
            if name in _stores(node.target):
                it = node.iter
                is_range = isinstance(it, ast.Call) and isinstance(it.func, ast.Name) and it.func.id == "range"
                facts["for_range" if is_range else "for_each"] = True
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name) and node.target.id == name:
            facts["accumulates"] = True
            if isinstance(node.value, ast.Constant) and isinstance(node.op, (ast.Add, ast.Sub)):
                facts["steps_by_constant"] = True
        elif isinstance(node, ast.Assign) and name in _stores(node):
            value = node.value
            facts["stores"] += 1
            called = {(c.func.attr if isinstance(c.func, ast.Attribute) else getattr(c.func, "id", ""))
                      for c in ast.walk(value) if isinstance(c, ast.Call)}
            if "input" in called:
                facts["from_input"] = True
            if called & {"pop", "popleft", "heappop"}:
                facts["from_pop"] = True
            if isinstance(value, ast.Constant) and isinstance(value.value, bool):
                facts["boolean"] = True
            if isinstance(value, ast.Attribute) and isinstance(value.value, ast.Name) and value.value.id == name:
                facts["walks"] = True          # node = node.next
            elif isinstance(node.targets[0], ast.Tuple) and isinstance(value, ast.Tuple):
                facts["parallel"] = True       # a, b = b, a % b
            elif any(isinstance(x, ast.Name) and x.id == name for x in ast.walk(value)):
                facts["accumulates"] = True
            if any(node in ast.walk(branch) for branch in guarded):
                facts["best"] = True
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id == name:
                facts["methods"].add("pop0" if func.attr == "pop" and node.args else func.attr)
            called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if called in ("heappush", "heappop", "heapify") and node.args \
                    and isinstance(node.args[0], ast.Name) and node.args[0].id == name:
                facts["heap"] = True
        elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store) \
                and isinstance(node.value, ast.Name) and node.value.id == name:
            facts["item_store"] = True
    return facts


def role_of(name: str, scope: ast.AST, value: dict, changes: int, temporary: bool, fixed: bool,
            param: bool = False) -> str:
    facts = _facts(name, scope)
    methods = facts["methods"]
    kind = value.get("t", "")
    if facts.get("heap"):
        return "priority queue"
    if "popleft" in methods or "pop0" in methods or kind == "deque":
        return "queue"
    if kind == "list" and "pop" in methods and "append" in methods:
        return "stack"
    if kind in ("set", "frozenset"):
        return "set"
    if "entries" in value:
        return "dictionary"
    if "items" in value:
        return "list"
    if facts.get("walks"):
        return "walker"
    built = structures.kind_of(value)
    if built:
        kind = built[0].replace("circular ", "").replace("doubly ", "")
        # the variable that owns the structure is named after it; a parameter pointing into it is a node
        return "node" if param and built[1] is None else kind
    if "attrs" in value:
        return "object"
    if fixed:
        return "input" if facts.get("from_input") else "fixed value"
    if facts.get("for_range") or facts.get("steps_by_constant"):
        return "counter"
    if facts.get("for_each") or facts.get("from_pop"):
        return "current item"
    if facts.get("boolean") or kind == "bool":
        return "flag"
    if facts.get("best"):
        return "best so far"
    if facts.get("accumulates"):
        return "accumulator"
    if facts.get("from_input") and changes <= 1:
        return "input"
    if param:
        return "parameter"
    if temporary:
        return "temporary"
    return "fixed value" if changes <= 1 and facts["stores"] <= 1 else "variable"


def describe_variables(names: list[str], scope: ast.AST, final: dict, change_counts: dict,
                       temporaries: set[str], fixed: set[str], card: concepts.Card | None,
                       taught: dict[str, dict] | None = None,
                       inside: dict[str, tuple[str, str]] | None = None) -> list[dict]:
    described = []
    taught = taught or {}
    params = {a.arg for a in scope.args.args} if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)) else set()
    for name in names:
        value = final.get(name)
        if value is None or value.get("t") in HIDDEN_TYPES or name == "_":
            continue
        if name in taught:   # a stack, a queue, or a structure the agent was taught
            item = taught[name]
            meaning = concepts.name_hint(name, card, None) if item.get("builtin") else None
            described.append({"name": name, "role": item["kind"],
                              "meaning": meaning or f"an object that holds a {item['kind']} in its `.{item['field']}` attribute",
                              "how": None, "type": value.get("cls") or value.get("t")})
            continue
        if name in (inside or {}):   # a variable that names one node of a structure drawn elsewhere
            kind, owner = inside[name]
            described.append({"name": name, "role": "node", "meaning": f"one node of the {kind} that `{owner}` holds",
                              "how": None, "type": value.get("cls") or value.get("t")})
            continue
        role = role_of(name, scope, value, change_counts.get(name, 0), name in temporaries, name in fixed,
                       name in params)
        hint = concepts.name_hint(name, card, value.get("t"))
        plain = ROLE_TEXT[role]
        held = structures.kind_of(value)
        if held and held[1]:
            plain = f"an object that holds a {held[0]} in its `.{held[1]}` attribute"
            hint = None
        if name == "self":
            plain = "the object the method was called on" + (
                f"; it holds a {held[0]} in its `.{held[1]}` attribute" if held and held[1] else "")
            hint = None
        if name in fixed and _is_container(value):
            plain = "data the program starts with; it is only read"
        described.append({"name": name, "role": role, "meaning": hint or plain,
                          "how": plain if hint else None,
                          "type": value.get("cls") or value.get("t")})
    return described


# -------------------------------------------------------------------- sheet
def _starting(index: SourceIndex) -> list[dict]:
    """Module-level names that are given a literal value: the data a program without input starts from."""
    found = []
    for stmt in index.tree.body:
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            try:
                ast.literal_eval(stmt.value)
            except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
                continue
            found.append({"name": stmt.targets[0].id, "value": _short(index.segment(stmt.value), 90),
                          "line": stmt.lineno})
    return found[:6]


def _inputs(trace: dict) -> list[dict]:
    out = trace["stdout"]
    pairs = []
    for start, end in trace.get("input_spans", []):
        line_start = out.rfind("\n", 0, start) + 1
        pairs.append({"prompt": out[line_start:start].strip(), "value": out[start:end]})
    return pairs


def _result_output(trace: dict) -> str:
    """What the program printed once it had finished reading its input."""
    out = trace["stdout"]
    spans = trace.get("input_spans") or []
    if spans:
        after = out[spans[-1][1]:].lstrip("\n")
        if after.strip():
            return after
    return out


def _endpoints(fixed: dict) -> dict:
    """Which fixed values name the start and the goal of a search (for colouring the graph)."""
    marks = {}
    for name, value in fixed.items():
        if value.get("t") != "str":
            continue
        lowered = name.lower()
        if re.search(r"start|source|src|root|begin", lowered):
            marks["start"] = value["r"]
        elif re.search(r"goal|target|dest|end", lowered):
            marks["goal"] = value["r"]
    return marks


def build_sheet(code: str, stdin: str = "", seed: int | None = None, rows: str = "auto",
                files: dict[str, str] | None = None) -> dict:
    """Assemble the study sheet. ``rows`` is "auto", "steps", "calls" or "loop:<line>"."""
    analysis = analyze(code)
    if not analysis["ok"]:
        err = analysis["syntax_error"]
        return {"ok": False, "reason": "syntax",
                "message": f"{err['type']} on line {err['line']}: {err['message']}. {err['hint']}"}
    trace = trace_program(code, stdin, seed=seed, files=files)
    steps = trace["steps"]
    if trace["error"] and trace["error"]["type"] == "EOFError":
        return {"ok": False, "reason": "needs_input",
                "message": "The program asks for more input than it was given. "
                           "Run it once and answer its questions first."}
    if not steps:
        return {"ok": False, "reason": "empty", "message": "The program did not execute any line."}

    index = SourceIndex(code)
    card = concepts.detect(index)
    # linked lists and trees the program built: they decide the card when no algorithm was recognised
    seen_last: dict[str, dict] = {}
    for step in steps:
        for frame in step["stack"]:
            seen_last.update(frame.get("locals", {}))
    final_vars = trace.get("final_vars") or {}
    everything = {**final_vars, **{k: v for k, v in seen_last.items() if k not in final_vars}}
    built = structures.find(everything)
    # structures the agent has been taught, and objects that neither a rule nor a card can name
    classes = learning.class_facts(index)
    taught = learning.recognise(everything, classes, steps)
    unknown = learning.candidates(everything, classes, steps)
    built = taught + [b for b in built if b["variable"] not in {t["variable"] for t in taught}]
    learned_card = None
    if card is None and taught and taught[0].get("builtin"):
        card = concepts.CARDS[taught[0]["builtin"]]        # a stack or a queue, known by how it behaved
    elif card is None and taught:
        learned_card = next((c for c in learning.cards() if c["id"] == taught[0]["learned"]), None)
    if learned_card:
        card = concepts.Card(learned_card["id"], learned_card["name"][:1].upper() + learned_card["name"][1:],
                             learned_card["idea"], tuple(learned_card["how"]), tuple(learned_card["notes"]),
                             {}, learned_card.get("complexity", ""))
    elif card is None and built:
        card = concepts.card_for_structure(built[0]["kind"])
    loops = find_loops(index, steps)
    has_calls = any(s.get("calls") and s["calls"] != "__init__" for s in steps)  # constructors are not "calls" to tabulate
    chosen = main_loop(loops)
    # A table of calls explains recursion; for anything else the learner's own lines are the better rows.
    def repeats(step: dict) -> bool:
        names = [f.get("func") for f in step["stack"] if f.get("func") not in ("<module>", "__init__")]
        return len(names) != len(set(names))
    recursion = any(repeats(s) for s in steps)
    main_lines = sum(1 for s in steps if s["fid"] == 0 and s["event"] == "line" and not isinstance(
        index.stmt_at.get(s["line"]), (ast.FunctionDef, ast.ClassDef, ast.Import, ast.ImportFrom)))
    fold = rows != "steps" and main_lines >= 2
    mode = "loop" if chosen else "calls" if recursion else "steps"
    if chosen and chosen["function"]:
        # a loop inside a recursive function belongs to many calls at once: tabulate the calls instead
        fn = next((n for n in ast.walk(index.tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                   and n.name == chosen["function"]), None)
        if fn and any(isinstance(n, ast.Call) and (
                (isinstance(n.func, ast.Name) and n.func.id == fn.name)
                or (isinstance(n.func, ast.Attribute) and n.func.attr == fn.name)) for n in ast.walk(fn)):
            mode = "calls"   # also a method that calls itself through self.name(...)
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
        table = step_table(index, steps, stdout, fold=fold)

    # variables: the columns of the table, the fixed data, then the temporaries used in the working
    scope = table.pop("scope") or index.tree
    fixed_values = table.pop("fixed")
    change_counts: dict[str, int] = {}
    final: dict[str, dict] = {}
    for step in steps:
        for frame in step["stack"]:
            final.update(frame.get("locals", {}))
        for ch in step["changes"]:
            if ch["kind"] in ("new", "upd"):
                change_counts[ch["name"]] = change_counts.get(ch["name"], 0) + 1
    first_seen: dict[str, int] = {}
    in_function = isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef))
    region = scope if (in_function or mode != "loop") else chosen["node"]
    relevant = {n.id for n in ast.walk(region) if isinstance(n, ast.Name)} | set(fixed_values)
    if in_function:
        for arg in scope.args.args:
            first_seen[arg.arg] = scope.lineno
    for node in walk_scope(scope):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and node.id in relevant:
            first_seen[node.id] = min(first_seen.get(node.id, node.lineno), node.lineno)
    column_names = [c["name"] for c in table["columns"]] if mode != "calls" else []
    others = sorted((n for n in first_seen if n not in column_names),
                    key=lambda n: (n not in fixed_values, first_seen[n]))
    # a temporary is born inside the loop; a name set up before the loop is part of its state
    born_inside = {n for n in others if mode == "loop" and first_seen[n] >= chosen["line"]}
    temporaries = (born_inside if mode == "loop" else set(others)) - set(fixed_values)
    part_of = {}
    for item in built:
        if item.get("view"):
            continue
        root = item["value"] if item["name"] == item["variable"] else next(
            (v for a, v in item["value"].get("attrs", {}).items() if item["name"].endswith("." + a)), item["value"])
        for name, value in everything.items():
            if name != item["variable"] and "attrs" in value and structures._inside(value, root):
                part_of.setdefault(name, (item["kind"], item["name"]))
    if mode == "steps":
        # a variable that only names one node of a structure is not given a column of its own:
        # the node is seen in the drawing of the structure it belongs to
        table["columns"] = [c for c in table["columns"] if c["name"] not in part_of]
        for row in table["rows"]:
            for name in part_of:
                row.get("cells", {}).pop(name, None)
        column_names = [c["name"] for c in table["columns"]]
        others = [n for n in others if n not in column_names]
    variables = describe_variables((column_names + [n for n in part_of if n in first_seen and n not in column_names]
                                    + [n for n in others if n not in part_of])[:16], scope, final, change_counts,
                                   temporaries, set(fixed_values), card, {t["variable"]: t for t in taught},
                                   part_of)

    fixed = [{"name": n, "value": v} for n, v in list(fixed_values.items())[:8]]
    purpose = tutor.detect_purpose(index)
    if card:
        how, notes = list(card.how), list(card.notes)
    else:
        how = [re.sub(r"^\*\*Line (\d+)\*\* `[^`]*` — ", r"**Line \1** ", row)
               for row in tutor.walkthrough(index, trace)[:10]]
        notes = []
    cx = analysis["complexity"]
    if card:  # a recognised algorithm has a known result; the structural estimate would only confuse
        if card.complexity:
            notes.append(card.complexity)
    else:
        line = f"Line {table['loop_line']}:" if table.get("loop_line") else None
        reason = next((r for r in cx["time_reasons"] if line and r.startswith(line)), cx["time_reasons"][0])
        notes.append(f"Estimated time complexity {cx['time']}. {reason}")
        if cx["space"] != "O(1)":
            notes.append(f"Estimated extra memory {cx['space']}. {cx['space_reasons'][0]}")
    if mode == "loop":
        made = next(lp["iterations"] for lp in loops if lp["line"] == table["loop_line"])
        notes.append(f"In this run the loop on line {table['loop_line']} made {made} pass(es) "
                     f"and the whole program executed {len(steps)} steps.")
    for issue in analysis["issues"]:
        if issue["severity"] in ("error", "warning") and len(notes) < 9:
            notes.append(f"Line {issue['line']}: {issue['message']}")

    for item in built[:2]:
        if len(notes) < 9:
            notes.append(f"`{item['name']}` is a {item['kind']}: {item['facts'][0]}")

    error = trace["error"]
    return {
        "ok": True,
        "title": card.name if card else (purpose[0].upper() + purpose[1:] if purpose else "Program trace"),
        "idea": card.idea if card else None,
        "recognised": bool(card),
        "status": trace["status"],
        "error": error and {"type": error["type"], "message": error["message"], "line": error.get("line"),
                            "friendly": error.get("friendly", "")},
        "code": code,
        "inputs": _inputs(trace),
        "fixed": fixed,
        "marks": _endpoints(fixed_values),
        "variables": variables,
        # what is already drawn under "Example input" is not drawn a second time
        "structures": [{"name": s["name"], "variable": s["variable"], "kind": s["kind"],
                        "facts": s["facts"], "value": s["value"],
                        **{k: s[k] for k in ("view", "field", "front", "learned", "builtin") if k in s}} for s in built
                       if s["variable"] not in fixed_values],
        # objects no rule and no card can name: the agent can ask a model about them and learn the answer
        "unknown": unknown,
        # values written into the code itself, for a program that reads no input
        "starting": _starting(index),
        "unknown_values": {u["variable"]: everything[u["variable"]] for u in unknown},
        "teacher": (learning.teacher() or (None, None))[1] if unknown else None,
        "learned_card": learned_card and {"id": learned_card["id"], "taught_by": learned_card["taught_by"],
                                          "learned_at": learned_card["learned_at"]},
        "table": table,
        "loops": [{"line": lp["line"], "header": lp["header"], "iterations": lp["iterations"],
                   "function": lp["function"], "nested": lp["nested"]} for lp in loops],
        "has_calls": has_calls,
        "output": _result_output(trace)[-1500:],
        "steps": len(steps),
        "how": how,
        "notes": notes,
    }
