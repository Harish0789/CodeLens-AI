"""Heuristic time / space complexity estimation from the AST.

The estimate is a growth class ``n^p * (log n)^l`` or exponential, obtained by
walking loops, comprehensions, known library calls and recursion patterns.  It
is an *estimate with reasons*, not a proof - the reasons are shown to the
learner so the result can be checked against the code.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass

from .source import SourceIndex

LINEAR_CALLS = {"sum", "max", "min", "any", "all", "list", "tuple", "set", "sorted", "reversed"}
LINEAR_METHODS = {"index", "count", "remove", "insert", "reverse", "join", "copy", "extend"}
SUP = {"2": "²", "3": "³", "4": "⁴", "5": "⁵"}


@dataclass(frozen=True, order=True)
class Cost:
    """Growth class; ordering compares exponential first, then power, then logs."""
    expo: int = 0
    power: int = 0
    logs: int = 0

    def times(self, other: "Cost") -> "Cost":
        return Cost(max(self.expo, other.expo), self.power + other.power, self.logs + other.logs)

    def label(self) -> str:
        if self.expo:
            return "O(2ⁿ)"
        parts = []
        if self.power == 1:
            parts.append("n")
        elif self.power > 1:
            parts.append("n" + SUP.get(str(self.power), "^" + str(self.power)))
        if self.logs == 1:
            parts.append("log n")
        elif self.logs > 1:
            parts.append("log" + SUP.get(str(self.logs), "^" + str(self.logs)) + " n")
        return "O(" + (" ".join(parts) if parts else "1") + ")"


CONST, LOG, LINEAR, EXPO = Cost(), Cost(logs=1), Cost(power=1), Cost(expo=1)


def _is_constant_expr(node: ast.AST) -> bool:
    return all(isinstance(n, (ast.Constant, ast.operator, ast.unaryop, ast.BinOp, ast.UnaryOp,
                              ast.Tuple, ast.List, ast.Load, ast.expr_context))
               for n in ast.walk(node))


def _scales_var(body: list[ast.stmt], names: set[str]) -> bool:
    """True when the body multiplies / divides one of ``names`` (i *= 2, n //= 10 ...)."""
    scaling = (ast.Mult, ast.Div, ast.FloorDiv, ast.LShift, ast.RShift)
    for stmt in body:
        for node in ast.walk(stmt):
            if (isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name)
                    and node.target.id in names and isinstance(node.op, scaling)):
                return True
            if (isinstance(node, ast.Assign) and len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name) and node.targets[0].id in names
                    and isinstance(node.value, ast.BinOp) and isinstance(node.value.op, scaling)
                    and any(isinstance(x, ast.Name) and x.id == node.targets[0].id
                            for x in ast.walk(node.value))):
                return True
    return False


def _has_midpoint(body: list[ast.stmt]) -> bool:
    """Binary-search style ``mid = (lo + hi) // 2`` inside the loop."""
    for stmt in body:
        for node in ast.walk(stmt):
            if (isinstance(node, ast.Assign) and isinstance(node.value, ast.BinOp)
                    and isinstance(node.value.op, (ast.FloorDiv, ast.RShift))
                    and isinstance(node.value.left, ast.BinOp)
                    and isinstance(node.value.left.op, (ast.Add, ast.Sub))):
                return True
    return False


class Estimator:
    def __init__(self, index: SourceIndex):
        self.index = index
        self.functions = index.functions()
        self.memo: dict[str, Cost] = {}
        self.in_progress: set[str] = set()
        self.reasons: list[str] = []
        self.space = CONST
        self.space_reasons: list[str] = []
        self.lists = list_names(index.tree)

    # ---------------------------------------------------------------- time
    def block(self, stmts: list[ast.stmt], depth: int = 0) -> Cost:
        cost = CONST
        for stmt in stmts:
            cost = max(cost, self.stmt(stmt, depth))
        return cost

    def stmt(self, node: ast.stmt, depth: int) -> Cost:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return CONST  # a definition costs nothing until it is called
        if isinstance(node, (ast.For, ast.AsyncFor)):
            iters = self.for_iterations(node)
            body = self.block(node.body + node.orelse, depth + 1)
            header = self.expr(node.iter)
            total = max(iters.times(body), header)
            if iters != CONST:
                nest = " (nested: multiplies with the outer loop)" if depth else ""
                self.reasons.append(
                    f"Line {node.lineno}: `for` loop over `{self.index.segment(node.iter)}` "
                    f"runs about {'n' if iters == LINEAR else 'log n'} times{nest}.")
            return total
        if isinstance(node, ast.While):
            iters = self.while_iterations(node)
            body = self.block(node.body + node.orelse, depth + 1)
            if iters != CONST:
                growth = "log n (the loop variable is halved / doubled)" if iters == LOG else "n"
                nest = " (nested: multiplies with the outer loop)" if depth else ""
                self.reasons.append(f"Line {node.lineno}: `while {self.index.segment(node.test)}` "
                                    f"runs about {growth} times{nest}.")
            return max(iters.times(body), self.expr(node.test))
        if isinstance(node, ast.If):
            return max(self.expr(node.test), self.block(node.body, depth), self.block(node.orelse, depth))
        if isinstance(node, ast.Try):
            parts = node.body + node.orelse + node.finalbody
            for handler in node.handlers:
                parts = parts + handler.body
            return self.block(parts, depth)
        if isinstance(node, (ast.With, ast.AsyncWith)):
            return self.block(node.body, depth)
        cost = CONST
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.expr):
                cost = max(cost, self.expr(child))
        return cost

    def for_iterations(self, node: ast.For) -> Cost:
        it = node.iter
        if isinstance(it, (ast.List, ast.Tuple, ast.Set, ast.Constant)):
            return CONST
        if isinstance(it, ast.Call) and isinstance(it.func, ast.Name):
            if it.func.id == "range" and all(_is_constant_expr(a) for a in it.args):
                return CONST
            if it.func.id in ("enumerate", "reversed", "zip", "sorted") and it.args:
                if all(isinstance(a, (ast.List, ast.Tuple, ast.Constant)) for a in it.args):
                    return CONST
        return LINEAR

    def while_iterations(self, node: ast.While) -> Cost:
        names = {n.id for n in ast.walk(node.test) if isinstance(n, ast.Name)}
        if self._constant_bound(node.test, names):
            return CONST
        if _scales_var(node.body, names) or _has_midpoint(node.body):
            return LOG
        return LINEAR

    def _constant_bound(self, test: ast.AST, names: set[str]) -> bool:
        """`i = 0 ... while i < 5`: a counter that starts and stops at literals."""
        if not names or not isinstance(test, ast.Compare):
            return False
        if any(isinstance(n, ast.Call) for n in ast.walk(test)):
            return False
        for name in names:
            starts = [n.value for n in ast.walk(self.index.tree)
                      if isinstance(n, ast.Assign)
                      and any(isinstance(t, ast.Name) and t.id == name for t in n.targets)]
            if not starts or not all(isinstance(v, ast.Constant) for v in starts):
                return False
        return True

    def expr(self, node: ast.AST | None) -> Cost:
        if node is None:
            return CONST
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            loops, setup = CONST, CONST
            for gen in node.generators:
                setup = max([setup, self.expr(gen.iter)] + [self.expr(c) for c in gen.ifs])
                if not isinstance(gen.iter, (ast.List, ast.Tuple, ast.Constant)):
                    loops = loops.times(LINEAR)
            if isinstance(node, ast.DictComp):
                item = max(self.expr(node.key), self.expr(node.value))
            else:
                item = self.expr(node.elt)
            total = max(loops.times(item), setup)
            if loops != CONST:
                self.reasons.append(f"Line {node.lineno}: the comprehension does "
                                    f"{total.label()} work in total.")
            return total
        cost = CONST
        if isinstance(node, ast.Call):
            cost = self.call(node)
        elif isinstance(node, ast.Compare) and any(isinstance(op, (ast.In, ast.NotIn)) for op in node.ops):
            for held in node.comparators:
                if isinstance(held, ast.Name) and held.id in self.lists:
                    self.reasons.append(f"Line {node.lineno}: `{self.index.segment(node)}` scans the list "
                                        f"`{held.id}` item by item - O(n) for every test.")
                    cost = LINEAR
        elif (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult)
              and isinstance(node.left, ast.List) and not _is_constant_expr(node.right)):
            cost = LINEAR  # [0] * n allocates n items
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.expr, ast.keyword)):
                cost = max(cost, self.expr(child))
        return cost

    def call(self, node: ast.Call) -> Cost:
        func = node.func
        if isinstance(func, ast.Name):
            if func.id == "sorted":
                self.reasons.append(f"Line {node.lineno}: `sorted()` costs O(n log n).")
                return Cost(power=1, logs=1)
            if func.id in LINEAR_CALLS and node.args and not _is_constant_expr(node.args[0]):
                return LINEAR
            if func.id in self.functions:
                return self.function(func.id)
        elif isinstance(func, ast.Attribute):
            if func.attr == "sort":
                self.reasons.append(f"Line {node.lineno}: `.sort()` costs O(n log n).")
                return Cost(power=1, logs=1)
            if func.attr == "pop" and node.args and isinstance(node.args[0], ast.Constant) \
                    and node.args[0].value == 0 and not (isinstance(func.value, ast.Name)
                                                         and func.value.id not in self.lists):
                self.reasons.append(f"Line {node.lineno}: `.pop(0)` moves every remaining item one place "
                                    f"forward - O(n) each time.")
                return LINEAR
            if func.attr in LINEAR_METHODS:
                return LINEAR
        return CONST

    # ----------------------------------------------------------- recursion
    def function(self, name: str) -> Cost:
        if name in self.memo:
            return self.memo[name]
        if name in self.in_progress:
            return CONST  # the recursive call itself is accounted for by the caller
        self.in_progress.add(name)
        fn = self.functions[name]
        work = self.block(fn.body, 0)
        self_calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call)
                      and isinstance(n.func, ast.Name) and n.func.id == name]
        cost = work
        if self_calls:
            cost = self.recursion(fn, self_calls, work)
        self.in_progress.discard(name)
        self.memo[name] = cost
        return cost

    def recursion(self, fn: ast.FunctionDef, calls: list[ast.Call], work: Cost) -> Cost:
        memoised = any(isinstance(d, (ast.Name, ast.Attribute, ast.Call))
                       and ("cache" in ast.dump(d)) for d in fn.decorator_list)
        divisive = any(self._divides(arg) for call in calls for arg in call.args)
        branching = self._max_calls_per_statement(fn, calls)
        where = f"Line {fn.lineno}: `{fn.name}` is recursive"
        if memoised:
            self.reasons.append(f"{where} and memoised, so each sub-problem is solved once.")
            self.grow_space(LINEAR, f"Line {fn.lineno}: the cache of `{fn.name}` stores one result per sub-problem.")
            return LINEAR.times(work)
        if branching >= 2 and not divisive:
            self.reasons.append(f"{where} with {branching} calls per invocation on slightly smaller "
                                f"inputs - the call tree doubles at every level.")
            self.grow_space(LINEAR, f"Line {fn.lineno}: recursion depth grows linearly (call stack).")
            return EXPO
        if branching >= 2:
            self.reasons.append(f"{where}, splitting the input into halves (divide and conquer).")
            self.grow_space(LOG, f"Line {fn.lineno}: recursion depth is about log n (call stack).")
            return LINEAR.times(LOG) if work != CONST else LINEAR
        if divisive:
            self.reasons.append(f"{where} and halves its input on each call.")
            self.grow_space(LOG, f"Line {fn.lineno}: recursion depth is about log n (call stack).")
            return LOG if work == CONST else work
        self.reasons.append(f"{where} and reduces its input by a constant each call (about n calls).")
        self.grow_space(LINEAR, f"Line {fn.lineno}: one stack frame per recursive call (depth n).")
        return LINEAR.times(work)

    @staticmethod
    def _divides(arg: ast.AST) -> bool:
        for node in ast.walk(arg):
            if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.FloorDiv, ast.Div, ast.RShift)):
                return True
            if isinstance(node, ast.Slice):
                return True
            if isinstance(node, ast.Name) and node.id in ("mid", "middle", "half"):
                return True
        return False

    def _max_calls_per_statement(self, fn: ast.FunctionDef, calls: list[ast.Call]) -> int:
        """Most self-calls that execute together (calls in if/else arms are alternatives)."""
        ids = {id(c) for c in calls}
        best = 1
        for node in ast.walk(fn):
            if isinstance(node, ast.stmt) and not isinstance(
                    node, (ast.If, ast.For, ast.While, ast.FunctionDef, ast.Try, ast.With)):
                count = sum(1 for n in ast.walk(node) if id(n) in ids)
                best = max(best, count)
        if best == 1:  # e.g. merge sort: two separate statements in the same block
            for node in ast.walk(fn):
                body = getattr(node, "body", None)
                if isinstance(body, list):
                    direct = sum(1 for stmt in body
                                 if not isinstance(stmt, (ast.If, ast.For, ast.While, ast.Try))
                                 and any(id(n) in ids for n in ast.walk(stmt)))
                    best = max(best, direct)
        return best

    # ---------------------------------------------------------------- space
    def grow_space(self, cost: Cost, reason: str) -> None:
        if cost > self.space:
            self.space = cost
        if reason not in self.space_reasons:
            self.space_reasons.append(reason)

    def scan_space(self) -> None:
        tree = self.index.tree
        for node in ast.walk(tree):
            if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp)):
                dims = sum(1 for g in node.generators
                           if not isinstance(g.iter, (ast.List, ast.Tuple, ast.Constant)))
                inner = isinstance(getattr(node, "elt", None), (ast.ListComp, ast.List, ast.BinOp))
                if dims:
                    power = dims + (1 if inner and self._sized(node.elt) else 0)
                    self.grow_space(Cost(power=power),
                                    f"Line {node.lineno}: the comprehension builds a collection that grows with the input.")
            elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
                if (isinstance(node.left, (ast.List, ast.Constant)) and not _is_constant_expr(node.right)
                        and isinstance(node.left, ast.List)):
                    self.grow_space(LINEAR, f"Line {node.lineno}: `{self.index.segment(node)}` allocates a list of size n.")
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr in ("append", "add", "insert", "extend", "appendleft", "setdefault"):
                    loops = [a for a in self.index.ancestors(node) if isinstance(a, (ast.For, ast.While))]
                    loops = [lp for lp in loops if not isinstance(lp, ast.For)
                             or self.for_iterations(lp) != CONST]
                    if loops:
                        self.grow_space(LINEAR, f"Line {node.lineno}: `.{node.func.attr}()` inside a loop "
                                                f"grows a collection with the input.")
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                if node.func.id in ("list", "sorted", "set", "dict", "tuple") and node.args \
                        and not _is_constant_expr(node.args[0]):
                    self.grow_space(LINEAR, f"Line {node.lineno}: `{node.func.id}()` creates a new collection of size n.")
            elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store):
                loops = [a for a in self.index.ancestors(node) if isinstance(a, (ast.For, ast.While))]
                if loops and isinstance(node.value, ast.Name) and self._is_dict(node.value.id):
                    self.grow_space(LINEAR, f"Line {node.lineno}: the dictionary `{node.value.id}` gains "
                                            f"entries inside a loop.")

    @staticmethod
    def _sized(node: ast.AST) -> bool:
        if isinstance(node, ast.ListComp):
            return True
        return isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult) \
            and isinstance(node.left, ast.List) and not _is_constant_expr(node.right)

    def _is_dict(self, name: str) -> bool:
        for node in ast.walk(self.index.tree):
            if (isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name
                                                     for t in node.targets)):
                value = node.value
                if isinstance(value, ast.Dict):
                    return True
                if isinstance(value, ast.Call) and isinstance(value.func, ast.Name) \
                        and value.func.id in ("dict", "defaultdict", "Counter"):
                    return True
        return False


def estimate(index: SourceIndex) -> dict:
    est = Estimator(index)
    time_cost = est.block(index.tree.body)
    # Functions that are defined but only called indirectly still matter.
    for name in est.functions:
        if name not in est.memo and _is_called(index.tree, name):
            time_cost = max(time_cost, est.function(name))
    est.scan_space()
    reasons = list(dict.fromkeys(est.reasons))
    if not reasons:
        reasons = ["No loops or recursion whose length depends on the input - a fixed number of steps."]
    space_reasons = est.space_reasons or [
        "Only a fixed number of simple variables are stored, regardless of input size."]
    return {
        "time": time_cost.label(), "space": est.space.label(),
        # sortable: a smaller rank is a slower-growing class
        "time_rank": [time_cost.expo, time_cost.power, time_cost.logs],
        "space_rank": [est.space.expo, est.space.power, est.space.logs],
        "time_reasons": reasons[:8], "space_reasons": space_reasons[:6],
        "note": "Estimated from the code structure; n stands for the size of the input.",
    }


def list_names(tree: ast.AST) -> set[str]:
    """Names that only ever hold a list (assigned from a list display, list(), sorted(), .split() ...)."""
    made: dict[str, bool] = {}

    def is_list(value: ast.AST) -> bool:
        if isinstance(value, (ast.List, ast.ListComp)):
            return True
        if isinstance(value, ast.Call):
            func = value.func
            name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
            return name in ("list", "sorted", "split", "readlines", "copy") and not (
                name == "copy" and not isinstance(func, ast.Attribute))
        if isinstance(value, ast.BinOp) and isinstance(value.op, (ast.Add, ast.Mult)):
            return is_list(value.left) or is_list(value.right)
        return False

    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    made[target.id] = made.get(target.id, True) and is_list(node.value)
    return {name for name, always in made.items() if always}


def _is_called(tree: ast.AST, name: str) -> bool:
    return any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == name
               for n in ast.walk(tree))
