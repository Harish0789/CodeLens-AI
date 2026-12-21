"""Efficiency advice: where a program spends more time than it has to, and what to change.

Each finding names the costly construct, the cost now and the cost after the
change. Some findings also carry a ``rewrite``: a function that applies the
change to the whole program. A rewrite is only *proposed* here - the agent runs
the rewritten program in the sandbox and keeps it only if it prints exactly what
the original printed (see ``agents/workspace.tool_test_speedup``). The
conditions checked before offering a rewrite are deliberately strict: when a
list's order or duplicates could matter, the finding stays advice.
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from typing import Callable

from .complexity import list_names
from .source import LOOP_NODES, SourceIndex

Rewrite = Callable[[str], "str | None"]


@dataclass
class Finding:
    id: str
    line: int
    title: str
    problem: str            # what costs time, in terms of this program
    change: str             # what to do instead
    now: str                # cost of the construct as written
    better: str             # cost after the change
    example: str = ""       # a short before/after sketch
    rewrite: Rewrite | None = None

    def public(self) -> dict:
        return {"id": self.id, "line": self.line, "title": self.title, "problem": self.problem,
                "change": self.change, "now": self.now, "better": self.better,
                "example": self.example, "auto": self.rewrite is not None}


# ------------------------------------------------------------------ helpers
def _parents(tree: ast.AST) -> dict[int, ast.AST]:
    return {id(child): node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}


def _ancestors(node: ast.AST, parents: dict[int, ast.AST]):
    while id(node) in parents:
        node = parents[id(node)]
        yield node


def _in_loop(node: ast.AST, parents: dict[int, ast.AST]) -> ast.AST | None:
    """The loop (or comprehension) this node repeats in, stopping at the enclosing function."""
    for up in _ancestors(node, parents):
        if isinstance(up, LOOP_NODES + (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            return up
        if isinstance(up, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            return None
    return None


def _in_function(node: ast.AST, parents: dict[int, ast.AST]) -> ast.FunctionDef | None:
    return next((up for up in _ancestors(node, parents)
                 if isinstance(up, (ast.FunctionDef, ast.AsyncFunctionDef))), None)


def _method(node: ast.AST) -> tuple[str, str] | None:
    """('queue', 'pop') for the call `queue.pop(...)`."""
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
        return node.func.value.id, node.func.attr
    return None


def _splice(source: str, edits: list[tuple[ast.AST, str]]) -> str:
    """Replace the text of the given nodes (positions are taken from the tree the source was parsed into)."""
    lines = source.split("\n")
    for node, new in sorted(edits, key=lambda e: (e[0].lineno, e[0].col_offset), reverse=True):
        first = lines[node.lineno - 1].encode("utf-8")
        last = lines[node.end_lineno - 1].encode("utf-8")
        merged = first[:node.col_offset].decode("utf-8") + new + last[node.end_col_offset:].decode("utf-8")
        lines[node.lineno - 1:node.end_lineno] = [merged]
    return "\n".join(lines)


def _add_import(source: str, statement: str) -> str:
    if re.search(rf"^\s*{re.escape(statement)}\s*$", source, re.M):
        return source
    tree = ast.parse(source)
    at = 0
    for stmt in tree.body:
        is_doc = isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str)
        if isinstance(stmt, (ast.Import, ast.ImportFrom)) or (is_doc and at == 0):
            at = stmt.end_lineno
        else:
            break
    lines = source.split("\n")
    lines[at:at] = [statement] if at else [statement, ""]
    return "\n".join(lines)


def _checked(rewrite: Rewrite) -> Rewrite:
    """A rewrite must give a program that still parses and differs from the original."""
    def run(source: str) -> str | None:
        try:
            new = rewrite(source)
            if new and new != source:
                ast.parse(new)
                return new
        except (SyntaxError, ValueError, IndexError, KeyError, AttributeError):
            pass
        return None
    return run


def _uses(tree: ast.AST, name: str, parents: dict[int, ast.AST]) -> list[tuple[str, ast.AST]]:
    """How a name is used, one entry per occurrence: ('append', call), ('in', compare), ('other', node) ..."""
    found = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Name) and node.id == name):
            continue
        up = parents.get(id(node))
        top = parents.get(id(up)) if up is not None else None
        if isinstance(node.ctx, ast.Store):
            found.append(("assign" if isinstance(up, ast.Assign) and len(up.targets) == 1 else "other", up))
        elif isinstance(up, ast.Attribute) and isinstance(top, ast.Call) and top.func is up:
            found.append((up.attr, top))
        elif isinstance(up, ast.Compare) and node in up.comparators \
                and all(isinstance(op, (ast.In, ast.NotIn)) for op in up.ops):
            found.append(("in", up))
        elif isinstance(up, (ast.If, ast.While)) and up.test is node:
            found.append(("truth", up))
        elif isinstance(up, ast.UnaryOp) and isinstance(up.op, ast.Not):
            found.append(("truth", up))
        elif isinstance(up, ast.Call) and isinstance(up.func, ast.Name) and up.func.id == "len":
            found.append(("len", up))
        else:
            found.append(("other", up))
    return found


def _list_start(value: ast.AST) -> str | None:
    """'empty' / 'items' when the value is a new list, else None."""
    if isinstance(value, ast.List):
        return "items" if value.elts else "empty"
    if isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id == "list" and not value.args:
        return "empty"
    return None


# ----------------------------------------------------------------- findings
def _membership(index: SourceIndex, parents: dict) -> list[Finding]:
    """`x in some_list` repeated: every test scans the list."""
    out = []
    tree = index.tree
    for name in sorted(list_names(tree)):
        uses = _uses(tree, name, parents)
        tests = [n for kind, n in uses if kind == "in"
                 and (_in_loop(n, parents) is not None or _in_function(n, parents) is not None)]
        if not tests or not any(kind == "append" for kind, _ in uses):
            continue
        line = min(t.lineno for t in tests)
        # safe to turn into a set only if the list is never read in order, counted or indexed
        simple = all(kind in ("assign", "append", "in", "truth") for kind, _ in uses)
        starts = [n for kind, n in uses if kind == "assign"]
        simple = simple and starts and all(_list_start(n.value) for n in starts) and all(
            len(call.args) == 1 and not call.keywords for kind, call in uses if kind == "append")

        def rewrite(source: str, name: str = name) -> str | None:
            tree = ast.parse(source)
            edits = []
            for kind, node in _uses(tree, name, _parents(tree)):
                if kind == "assign":
                    inside = ast.get_source_segment(source, node.value)
                    edits.append((node.value, "set()" if _list_start(node.value) == "empty" else "{" + inside[1:-1] + "}"))
                elif kind == "append":
                    attr = node.func
                    edits.append((attr, ast.get_source_segment(source, attr.value) + ".add"))
            return _splice(source, edits)

        out.append(Finding(
            "list_membership", line, f"`{name}` is a list, so every `in {name}` scans it",
            f"`{index.segment(tests[0])}` on line {line} compares against the items of `{name}` one by one. "
            f"The test is repeated, and `{name}` keeps growing, so the work adds up to about n² comparisons.",
            (f"Make `{name}` a set: `{name} = set()` and `{name}.add(x)` instead of `.append(x)`. "
             "A set finds an item by hashing it, not by scanning.") if simple else
            (f"Keep `{name}` as it is (its order is used elsewhere) and add a second variable, a set, "
             f"that holds the same items; test membership against the set."),
            "O(n) per test — O(n²) in total", "O(1) per test on average — O(n) in total",
            f"{name} = set()\n...\nif x not in {name}:\n    {name}.add(x)",
            _checked(rewrite) if simple else None))
    return out


def _front_pops(index: SourceIndex, parents: dict) -> list[Finding]:
    """`queue.pop(0)` / `insert(0, x)` on a list: everything behind the front is shifted."""
    out = []
    tree = index.tree
    names = sorted({m[0] for n in ast.walk(tree) if (m := _method(n)) and (
        (m[1] == "pop" and len(n.args) == 1 and isinstance(n.args[0], ast.Constant) and n.args[0].value == 0)
        or (m[1] == "insert" and len(n.args) == 2 and isinstance(n.args[0], ast.Constant) and n.args[0].value == 0))})
    lists = list_names(tree)
    for name in names:
        if name not in lists:
            continue
        uses = _uses(tree, name, parents)
        fronts = [n for kind, n in uses if kind in ("pop", "insert") and n.args
                  and isinstance(n.args[0], ast.Constant) and n.args[0].value == 0]
        sorts = [n for kind, n in uses if kind == "sort"]
        if sorts:
            continue  # a queue that is sorted on every pass is a priority queue: see _sorted_queue
        line = min(n.lineno for n in fronts)
        simple = all(kind in ("assign", "append", "in", "truth", "len", "extend") or
                     (kind in ("pop", "insert") and node in fronts) for kind, node in uses)
        starts = [n for kind, n in uses if kind == "assign"]
        simple = simple and starts and all(_list_start(n.value) for n in starts)

        def rewrite(source: str, name: str = name) -> str | None:
            tree = ast.parse(source)
            edits = []
            for kind, node in _uses(tree, name, _parents(tree)):
                if kind == "assign":
                    inside = ast.get_source_segment(source, node.value)
                    edits.append((node.value, "deque()" if _list_start(node.value) == "empty" else f"deque({inside})"))
                elif kind == "pop":
                    edits.append((node, f"{name}.popleft()"))
                elif kind == "insert":
                    edits.append((node, f"{name}.appendleft({ast.get_source_segment(source, node.args[1])})"))
            return _add_import(_splice(source, edits), "from collections import deque")

        out.append(Finding(
            "pop_front", line, f"`{name}.pop(0)` shifts the whole list every time",
            f"Removing the first item of a list (line {line}) moves every other item one place forward. "
            f"Used as a queue inside a loop, that is n moves for each of n items.",
            f"Use `collections.deque` for `{name}`: `popleft()` takes the first item without moving the rest."
            + ("" if simple else f" (`{name}` is also indexed, printed or passed on, so check those uses when you change it.)"),
            "O(n) per removal — O(n²) for the whole queue", "O(1) per removal — O(n) for the whole queue",
            f"from collections import deque\n{name} = deque([start])\n...\nnode = {name}.popleft()",
            _checked(rewrite) if simple else None))
    return out


def _pure(fn: ast.FunctionDef) -> bool:
    """No printing, input, global state or changes to its arguments: safe to remember results."""
    for node in ast.walk(fn):
        if isinstance(node, (ast.Global, ast.Nonlocal, ast.Yield, ast.YieldFrom)):
            return False
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("print", "input"):
            return False
        if isinstance(node, (ast.Attribute, ast.Subscript)) and isinstance(node.ctx, ast.Store):
            return False
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in (
                "append", "add", "pop", "remove", "extend", "insert", "update", "sort", "clear"):
            return False
    return True


def _recursion(index: SourceIndex, parents: dict) -> list[Finding]:
    out = []
    for fn in ast.walk(index.tree):
        if not isinstance(fn, ast.FunctionDef) or _in_function(fn, parents) is not None:
            continue
        if isinstance(parents.get(id(fn)), ast.ClassDef):
            continue
        calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Name) and n.func.id == fn.name]
        if not calls:
            continue
        cached = any("cache" in ast.dump(d) for d in fn.decorator_list)
        together = max((sum(1 for n in ast.walk(stmt) if n in calls) for stmt in ast.walk(fn)
                        if isinstance(stmt, (ast.Return, ast.Assign, ast.AugAssign, ast.Expr))), default=0)
        slicing = any(isinstance(n, ast.Slice) or (isinstance(n, ast.BinOp) and isinstance(n.op, (ast.FloorDiv, ast.Div)))
                      for call in calls for arg in call.args for n in ast.walk(arg))
        simple_args = all(isinstance(n, (ast.Name, ast.Constant, ast.BinOp, ast.UnaryOp, ast.operator, ast.unaryop,
                                         ast.expr_context)) for call in calls for arg in call.args for n in ast.walk(arg))
        if together >= 2 and not slicing and not cached:
            auto = simple_args and _pure(fn) and not fn.decorator_list

            def rewrite(source: str, name: str = fn.name) -> str | None:
                tree = ast.parse(source)
                target = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name)
                lines = source.split("\n")
                indent = lines[target.lineno - 1][:target.col_offset]
                lines.insert(target.lineno - 1, f"{indent}@lru_cache(maxsize=None)")
                return _add_import("\n".join(lines), "from functools import lru_cache")

            out.append(Finding(
                "memoize", fn.lineno, f"`{fn.name}` solves the same sub-problems again and again",
                f"Each call to `{fn.name}` makes {together} more calls on slightly smaller arguments, and those "
                f"overlap: `{fn.name}(n - 2)` is worked out once directly and again inside `{fn.name}(n - 1)`. "
                f"The number of calls roughly doubles each time n grows by one.",
                f"Remember each result the first time it is computed (memoisation): put "
                f"`@lru_cache(maxsize=None)` from `functools` above `def {fn.name}`. A loop that builds the "
                f"answers from the smallest case upwards does the same with no recursion at all.",
                "O(2ⁿ) calls", "O(n) calls — each argument is computed once",
                f"from functools import lru_cache\n\n@lru_cache(maxsize=None)\ndef {fn.name}(...):\n    ...",
                _checked(rewrite) if auto else None))
        elif together <= 1 and not slicing and len(calls) == 1 and not cached:
            out.append(Finding(
                "recursion_to_loop", fn.lineno, f"`{fn.name}` uses one stack frame per step",
                f"`{fn.name}` calls itself once per step, so n steps keep n calls waiting on the call stack "
                f"(and Python stops at a depth of about 1000).",
                "A loop with one accumulator variable does the same work and keeps nothing waiting.",
                "O(n) memory (call stack)", "O(1) memory — the time stays O(n)",
                "result = 1\nfor i in range(2, n + 1):\n    result = result * i"))
    return out


def _prime_loops(index: SourceIndex, parents: dict) -> list[Finding]:
    """for d in range(2, n): if n % d == 0: ... break  -> divisors come in pairs, stop at sqrt(n)."""
    out = []
    for loop in ast.walk(index.tree):
        if not (isinstance(loop, ast.For) and isinstance(loop.target, ast.Name)
                and isinstance(loop.iter, ast.Call) and isinstance(loop.iter.func, ast.Name)
                and loop.iter.func.id == "range" and len(loop.iter.args) == 2):
            continue
        start, stop = loop.iter.args
        if not (isinstance(start, ast.Constant) and start.value == 2):
            continue
        number = stop.id if isinstance(stop, ast.Name) else (
            stop.left.id if isinstance(stop, ast.BinOp) and isinstance(stop.left, ast.Name)
            and isinstance(stop.op, (ast.FloorDiv, ast.Add)) else None)
        if number is None or "**" in index.segment(stop) or "sqrt" in index.segment(stop):
            continue
        d = loop.target.id
        tests = [n for n in ast.walk(loop) if isinstance(n, ast.If) and any(
            isinstance(m, ast.BinOp) and isinstance(m.op, ast.Mod) and isinstance(m.left, ast.Name)
            and m.left.id == number and isinstance(m.right, ast.Name) and m.right.id == d
            for m in ast.walk(n.test))]
        if not tests:
            continue
        stops_early = any(isinstance(n, (ast.Break, ast.Return)) for t in tests for n in ast.walk(t))
        other_use = any(isinstance(n, ast.Name) and n.id == d and isinstance(n.ctx, ast.Load)
                        and not any(n in ast.walk(t.test) for t in tests) for n in ast.walk(loop))

        def rewrite(source: str, line: int = loop.lineno, number: str = number) -> str | None:
            tree = ast.parse(source)
            target = next(n for n in ast.walk(tree) if isinstance(n, ast.For) and n.lineno == line)
            return _splice(source, [(target.iter.args[1], f"int({number} ** 0.5) + 1")])

        out.append(Finding(
            "sqrt_bound", loop.lineno, f"The divisor loop tries every number below `{number}`",
            f"Line {loop.lineno} tests every candidate from 2 up to `{index.segment(stop)}`. Divisors come in "
            f"pairs (d × {number}/d), and one of each pair is no larger than √{number}; if none is found by "
            f"then, there is none.",
            f"Stop at the square root: `range(2, int({number} ** 0.5) + 1)`.",
            "O(n) divisions", "O(√n) divisions",
            f"for {d} in range(2, int({number} ** 0.5) + 1):",
            _checked(rewrite) if stops_early and not other_use else None))
    return out


def _growing_copies(index: SourceIndex, parents: dict) -> list[Finding]:
    out = []
    lists = list_names(index.tree)
    for node in ast.walk(index.tree):
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
                and _in_loop(node, parents) is not None and isinstance(node.value, ast.BinOp)
                and isinstance(node.value.op, ast.Add) and isinstance(node.value.left, ast.Name)
                and node.value.left.id == node.targets[0].id):
            continue
        name = node.targets[0].id
        if isinstance(node.value.right, ast.List) and len(node.value.right.elts) == 1:
            def rewrite(source: str, line: int = node.lineno, name: str = name) -> str | None:
                tree = ast.parse(source)
                target = next(n for n in ast.walk(tree) if isinstance(n, ast.Assign) and n.lineno == line)
                item = ast.get_source_segment(source, target.value.right.elts[0])
                return _splice(source, [(target, f"{name}.append({item})")])

            out.append(Finding(
                "list_concat", node.lineno, f"`{name} = {name} + [...]` copies the whole list each time",
                f"Line {node.lineno} builds a brand-new list from the old one plus one item on every pass, "
                f"so adding n items copies 1 + 2 + … + n items.",
                f"Add to the existing list instead: `{name}.append(item)`.",
                "O(n) per item — O(n²) in total", "O(1) per item — O(n) in total",
                f"{name}.append(item)", _checked(rewrite)))
        elif name not in lists and any(
                isinstance(s, ast.Assign) and isinstance(s.value, ast.Constant) and isinstance(s.value.value, str)
                and any(isinstance(t, ast.Name) and t.id == name for t in s.targets) for s in ast.walk(index.tree)):
            out.append(_string_building(name, node.lineno))
    for node in ast.walk(index.tree):
        if isinstance(node, ast.AugAssign) and isinstance(node.op, ast.Add) and isinstance(node.target, ast.Name) \
                and _in_loop(node, parents) is not None and any(
                    isinstance(s, ast.Assign) and isinstance(s.value, ast.Constant) and isinstance(s.value.value, str)
                    and any(isinstance(t, ast.Name) and t.id == node.target.id for t in s.targets)
                    for s in ast.walk(index.tree)):
            out.append(_string_building(node.target.id, node.lineno))
    seen, unique = set(), []
    for f in out:
        if (f.id, f.title) not in seen:
            seen.add((f.id, f.title))
            unique.append(f)
    return unique


def _string_building(name: str, line: int) -> Finding:
    return Finding(
        "string_concat", line, f"The text `{name}` is rebuilt on every pass",
        f"A string cannot be changed in place: `{name} + ...` on line {line} makes a new string each time. "
        f"For long results that is a lot of copying.",
        f"Collect the pieces in a list and join them once at the end: `''.join(pieces)`.",
        "up to O(n²) characters copied", "O(n)",
        f"pieces = []\nfor ...:\n    pieces.append(part)\n{name} = ''.join(pieces)")


LINEAR_SCANS = {"sum": "adds up", "max": "scans", "min": "scans", "sorted": "sorts"}


def _repeated_work(index: SourceIndex, parents: dict) -> list[Finding]:
    """Calls inside a loop that redo work on data the loop does not change, and scans hidden in methods."""
    out = []
    for node in ast.walk(index.tree):
        if not isinstance(node, ast.Call):
            continue
        loop = _in_loop(node, parents)
        if loop is None or not isinstance(loop, LOOP_NODES):
            continue
        method = _method(node)
        changed = {m[0] for n in ast.walk(loop) if (m := _method(n)) and m[1] in (
            "append", "pop", "remove", "insert", "extend", "sort", "clear", "add", "popleft", "reverse")}
        changed |= {t.id for n in ast.walk(loop) for t in ast.walk(n)
                    if isinstance(t, ast.Name) and isinstance(t.ctx, ast.Store)}
        changed |= {n.value.id for n in ast.walk(loop) if isinstance(n, ast.Subscript)
                    and isinstance(n.ctx, ast.Store) and isinstance(n.value, ast.Name)}
        if isinstance(node.func, ast.Name) and node.func.id in LINEAR_SCANS and len(node.args) == 1 \
                and isinstance(node.args[0], ast.Name) and node.args[0].id not in changed:
            arg = node.args[0].id
            out.append(Finding(
                "hoist", node.lineno, f"`{node.func.id}({arg})` is worked out again on every pass",
                f"`{arg}` does not change inside the loop on line {loop.lineno}, yet line {node.lineno} "
                f"{LINEAR_SCANS[node.func.id]} all of it each time round.",
                f"Compute it once, before the loop, and use the stored value inside.",
                "O(n) on each of n passes — O(n²)", "O(n) once",
                f"value = {node.func.id}({arg})\nfor ...:\n    ... value ..."))
        elif method and method[1] == "sort" and method[0] not in {
                t.id for t in ast.walk(loop) if isinstance(t, ast.Name) and isinstance(t.ctx, ast.Store)}:
            name = method[0]
            pops = any((m := _method(n)) and m[0] == name and m[1] == "pop" for n in ast.walk(loop))
            out.append(Finding(
                "sorted_queue" if pops else "sort_in_loop", node.lineno,
                (f"`{name}` is sorted on every pass to find the smallest item" if pops
                 else f"`{name}.sort()` runs on every pass of the loop"),
                f"Sorting the whole list costs O(n log n), and line {node.lineno} does it each time round the "
                f"loop on line {loop.lineno}" + (" just to take one item off the front." if pops else "."),
                ("Keep the items in a heap instead: `heapq.heappush(pq, item)` to add and `heapq.heappop(pq)` to "
                 "take the smallest. Each costs O(log n) and the list never needs sorting.") if pops else
                "Sort once, outside the loop; to keep a list sorted while adding to it, use `bisect.insort`.",
                "O(n log n) per pass", "O(log n) per pass" if pops else "O(n log n) once",
                "import heapq\nheapq.heappush(pq, (cost, node))\ncost, node = heapq.heappop(pq)" if pops else ""))
        elif method and method[1] in ("count", "index", "remove") and isinstance(node.func.value, ast.Name):
            name, what = method
            fix = {"count": f"Count everything in one pass first: `counts = Counter({name})` (from `collections`), "
                            f"then look up `counts[x]`.",
                   "index": f"Remember positions in a dictionary built once: `where = {{v: i for i, v in enumerate({name})}}`.",
                   "remove": f"Build a new list of the items to keep, or use a set if the order does not matter."}[what]
            out.append(Finding(
                f"{what}_in_loop", node.lineno, f"`{name}.{what}()` scans the list on every pass",
                f"`.{what}()` looks through `{name}` from the start each time, and line {node.lineno} is inside "
                f"the loop on line {loop.lineno}.",
                fix, "O(n) per pass — O(n²) in total", "O(1) per pass — O(n) in total"))
    return out


def _pair_loops(index: SourceIndex, parents: dict) -> list[Finding]:
    """Two nested index loops over one list that only compare pairs: a set or dictionary avoids the inner loop."""
    out = []
    for outer in ast.walk(index.tree):
        if not isinstance(outer, ast.For):
            continue
        for inner in ast.walk(outer):
            if inner is outer or not isinstance(inner, ast.For):
                continue
            for test in (n for n in ast.walk(inner) if isinstance(n, ast.If)):
                subs = [s for s in ast.walk(test.test) if isinstance(s, ast.Subscript) and isinstance(s.value, ast.Name)]
                names = {s.value.id for s in subs}
                eq = any(isinstance(c, ast.Compare) and any(isinstance(op, ast.Eq) for op in c.ops)
                         for c in ast.walk(test.test))
                swaps = any(isinstance(n, ast.Assign) and isinstance(n.targets[0], (ast.Tuple, ast.Subscript))
                            for n in ast.walk(inner))
                if len(subs) >= 2 and len(names) == 1 and eq and not swaps:
                    name = next(iter(names))
                    out.append(Finding(
                        "pair_loop", outer.lineno, f"Every pair of items in `{name}` is compared",
                        f"The loops on lines {outer.lineno} and {inner.lineno} look at each pair of positions "
                        f"to find a match (`{index.segment(test.test)}`): about n²/2 comparisons.",
                        "Go through the list once and remember what has been seen in a set (or a dictionary from "
                        "value to position); for each item, ask the set whether its partner was already seen.",
                        "O(n²)", "O(n)",
                        "seen = set()\nfor x in items:\n    if target - x in seen:   # or: if x in seen\n        ...\n    seen.add(x)"))
                    return out
    return out


CARD_NOTES = {
    "bubble": ("Bubble sort compares neighbours over and over: O(n²) whatever is done to it. Two things help in "
               "practice: stop as soon as a whole pass makes no swap (then a sorted list costs O(n)), and shorten "
               "each pass by the items already in place. For real work use `sorted()` / `.sort()`: O(n log n)."),
    "selection": "Selection sort always makes about n²/2 comparisons. Merge sort, or the built-in `sorted()`, needs O(n log n).",
    "insertion": "Insertion sort is O(n²) in the worst case but close to O(n) on nearly sorted data. For large unsorted data `sorted()` is O(n log n).",
    "linear": ("A linear search has to look at every item: O(n). If the data is sorted, binary search needs only "
               "O(log n) (`bisect` in the standard library). If you look things up many times, build a set or "
               "dictionary once and each lookup is O(1)."),
    "binary": "Binary search is already O(log n): each comparison halves what is left. There is nothing faster for sorted data without extra structure.",
    "bfs": "BFS handles each node and edge once: O(V + E). That is the best possible; keep `visited` as a set and the queue as a `deque`.",
    "dfs": "DFS handles each node and edge once: O(V + E). Keep `visited` as a set so the membership test stays O(1).",
    "ucs": "With a binary heap this is O(E log V), the standard cost. Skipping nodes that were already expanded keeps the queue small.",
    "astar": "The heap gives O(E log V) in the worst case; what really decides the speed of A* is the heuristic - the closer it is to the true remaining cost (without exceeding it), the fewer nodes are expanded.",
    "gcd": "Euclid's algorithm needs about log(min(a, b)) steps - already far better than trying every divisor.",
    "fib_loop": "One addition per number: O(n) time and O(1) memory. This is the efficient form.",
    "factorial_loop": "One multiplication per number: O(n). There is no shortcut for an exact factorial.",
    "hill": "Each step scores every neighbour. Scoring only what changed between a state and its neighbour (instead of the whole state) is the usual saving.",
    "forward": "Each pass re-checks every rule. Indexing rules by their premises, so that a new fact only wakes the rules that mention it, avoids the repeated passes.",
}


def suggest(source: str, card_key: str | None = None) -> list[Finding]:
    """Findings for a program, the ones with the largest effect first."""
    try:
        index = SourceIndex(source)
    except (SyntaxError, ValueError, RecursionError):
        return []
    parents = _parents(index.tree)
    found: list[Finding] = []
    for detector in (_recursion, _membership, _front_pops, _prime_loops, _growing_copies,
                     _repeated_work, _pair_loops):
        try:
            found.extend(detector(index, parents))
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            continue  # advice is optional: a detector that trips on unusual code is skipped
    order = {"memoize": 0, "list_membership": 1, "pop_front": 1, "sorted_queue": 1, "pair_loop": 2, "sqrt_bound": 2}
    found.sort(key=lambda f: (order.get(f.id, 3), f.line))
    return found[:8]


def algorithm_note(card_key: str | None) -> str | None:
    return CARD_NOTES.get(card_key or "")
