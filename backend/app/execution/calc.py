"""Worked calculations: a line of code rewritten with the values it actually used.

    new_cost = g + weight                      ->  new_cost = 2 + 4 = 6
    priority = new_cost + heuristic[neighbor]  ->  priority = 6 + heuristic['D'] = 6 + 4 = 10
    if node == goal:                           ->  'B' == 'G' -> False
    cost_so_far[neighbor] = new_cost           ->  cost_so_far['D'] = 6

This is what a teacher writes on the board during a dry run.  The values come
from the recorded state just before the line ran, so the arithmetic shown is
the arithmetic that happened.
"""
from __future__ import annotations

import ast
import copy
import re

SCALARS = {"int", "float", "bool", "str", "NoneType", "char"}   # char: a C / Java character such as 'a'
MAX_SCALAR = 28   # longer text is left as the variable name
MAX_CALC = 150
_MISSING = object()


def is_scalar(value: dict | None) -> bool:
    return bool(value) and value.get("t") in SCALARS


def _const(value: dict | None):
    """The Python object behind a short scalar value, or _MISSING."""
    if not is_scalar(value) or len(value["r"]) > MAX_SCALAR:
        return _MISSING
    try:
        return ast.literal_eval(value["r"])
    except (ValueError, SyntaxError):
        return _MISSING


def lookup(node: ast.AST, env: dict) -> dict | None:
    """Recorded value of a name, of ``container[index]`` or of ``object.attribute``, read off the state."""
    if isinstance(node, ast.Name):
        return env.get(node.id)
    if isinstance(node, ast.Attribute):
        owner = lookup(node.value, env)
        return owner["attrs"].get(node.attr) if owner and "attrs" in owner else None
    if not isinstance(node, ast.Subscript):
        return None
    base = lookup(node.value, env)
    if base is None:
        return None
    key = _index(node.slice, env)
    if key is _MISSING:
        return None
    if "items" in base and isinstance(key, int) and not isinstance(key, bool):
        position = key if key >= 0 else base.get("len", len(base["items"])) + key
        return base["items"][position] if 0 <= position < len(base["items"]) else None
    if "entries" in base:
        wanted = repr(key)
        return next((v for k, v in base["entries"] if k["r"] == wanted), None)
    return None


def _index(node: ast.AST, env: dict):
    """Value of a subscript index: a literal, a variable, or simple arithmetic on those (j + 1)."""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, (ast.Name, ast.Subscript)):
        return _const(lookup(node, env))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        inner = _index(node.operand, env)
        return -inner if isinstance(inner, int) and not isinstance(inner, bool) else _MISSING
    if isinstance(node, ast.BinOp):
        left, right = _index(node.left, env), _index(node.right, env)
        if all(isinstance(x, int) and not isinstance(x, bool) for x in (left, right)):
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                return left * right
            if isinstance(node.op, ast.FloorDiv) and right:
                return left // right
    return _MISSING


class _Substitute(ast.NodeTransformer):
    """Replace variable reads by their values; with ``deep`` also resolve subscripts."""

    def __init__(self, env: dict, deep: bool):
        self.env = env
        self.deep = deep

    def visit_Name(self, node: ast.Name):
        if isinstance(node.ctx, ast.Load):
            const = _const(self.env.get(node.id))
            if const is not _MISSING:
                return ast.Constant(const)
        return node

    def visit_Subscript(self, node: ast.Subscript):
        if self.deep and isinstance(node.ctx, ast.Load):
            const = _const(lookup(node, self.env))
            if const is not _MISSING:
                return ast.Constant(const)
        self.generic_visit(node)
        node.slice = _fold(node.slice)  # nums[0 + 1] reads better as nums[1]
        return node

    def visit_Attribute(self, node: ast.Attribute):
        # `cur.key` becomes the key that node holds (plain values only; an object keeps its name)
        if self.deep and isinstance(node.ctx, ast.Load):
            const = _const(lookup(node, self.env))
            # an empty link stays `cur.left`: "cur.left is None" says more than "None is None"
            if const is not _MISSING and const is not None and not isinstance(const, bool):
                return ast.Constant(const)
        return node

    def visit_Call(self, node: ast.Call):
        # arguments are worked out; the function, or the object a method is called on, keeps its name
        if (self.deep and isinstance(node.func, ast.Name) and node.func.id == "len" and len(node.args) == 1):
            measured = lookup(node.args[0], self.env)
            if measured is not None and "len" in measured:
                return ast.Constant(measured["len"])
        node.args = [_fold(self.visit(a)) for a in node.args]
        for keyword in node.keywords:
            keyword.value = self.visit(keyword.value)
        return node

    def _keep(self, node):  # these introduce their own variables; leave them as written
        return node

    visit_Lambda = visit_ListComp = visit_SetComp = visit_DictComp = visit_GeneratorExp = _keep
    visit_JoinedStr = _keep


def _fold(node: ast.AST) -> ast.AST:
    """`fact(4 - 1)` reads better as `fact(3)`: do the arithmetic inside call arguments."""
    if isinstance(node, ast.BinOp):
        left, right = _fold(node.left), _fold(node.right)
        if isinstance(left, ast.Constant) and isinstance(right, ast.Constant):
            a, b = left.value, right.value
            numeric = all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (a, b))
            try:
                if numeric and isinstance(node.op, ast.Add):
                    return ast.Constant(a + b)
                if numeric and isinstance(node.op, ast.Sub):
                    return ast.Constant(a - b)
                if numeric and isinstance(node.op, ast.Mult) and abs(a * b) < 10 ** 12:
                    return ast.Constant(a * b)
                if numeric and isinstance(node.op, ast.FloorDiv) and b:
                    return ast.Constant(a // b)
            except (ArithmeticError, TypeError):
                pass
    return node


def text(node: ast.AST, env: dict, deep: bool = False) -> str:
    try:
        shown = ast.unparse(_Substitute(env, deep).visit(copy.deepcopy(node)))
    except Exception:  # an exotic node: fall back to the source as written
        shown = ast.unparse(node)
    if isinstance(node, ast.Tuple) and shown.startswith("(") and shown.endswith(")"):
        shown = shown[1:-1]  # `a, b = ...` not `(a, b) = ...`
    return re.sub(r"\(\(([^()]* for [^()]*)\)\)", r"(\1)", shown)  # all((x for x in y)) -> all(x for x in y)


def describe_resume(step: dict, stmt: ast.stmt | None, after: dict) -> str | None:
    """What a line produced once the function it called had returned: `h = 3`."""
    if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
        names = _target_names(stmt.targets[0])
        result = _result(names, after) if names else None
        if result is not None:
            return _clip(f"{ast.unparse(stmt.targets[0]).strip('()')} = {result}")
        stored = lookup(stmt.targets[0], after) if not names else None  # `cur.left = Node(key)`
        if stored is not None and len(stored["r"]) <= 60:
            return _clip(f"{ast.unparse(stmt.targets[0])} = {stored['r']}")
    done = [f"{c['name']} = {c['after']}" for c in step["changes"]
            if c["fid"] == step["fid"] and c["kind"] in ("new", "upd") and len(c["after"]) <= 60]
    return ", ".join(done) or None


def stages(node: ast.AST, env: dict) -> list[str]:
    """The expression with names substituted, then with subscripts resolved (if different)."""
    first, second = text(node, env), text(node, env, deep=True)
    return [first] if first == second else [first, second]


def _clip(line: str) -> str:
    return line if len(line) <= MAX_CALC else line[: MAX_CALC - 1] + "…"


def _result(names: list[str], after: dict) -> str | None:
    shown = [after[n]["r"] for n in names if n in after and len(after[n]["r"]) <= 60]
    return ", ".join(shown) if shown and len(shown) == len(names) else None


def _target_names(target: ast.AST) -> list[str]:
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        return [name for elt in target.elts for name in _target_names(elt)]
    return []


def describe(step: dict, stmt: ast.stmt | None, env: dict, after: dict) -> str | None:
    """The worked form of the line executed in ``step`` (None when there is nothing to add)."""
    if stmt is None or step["event"] == "resume":
        return None
    finished = step["event"] in ("line", "return") and not step.get("calls")

    if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
        target = stmt.targets[0]
        parts = [text(target, env)] + stages(stmt.value, env)
        names = _target_names(target)
        result = _result(names, after) if finished and names else None
        if result is not None and result != parts[-1] and f"({result})" != parts[-1]:
            joiner = " = " if isinstance(target, ast.Name) else "  →  "
            return _clip(" = ".join(parts) + joiner + result)
        return _clip(" = ".join(parts))
    if isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
        return _clip(" = ".join([text(stmt.target, env)] + stages(stmt.value, env)))
    if isinstance(stmt, ast.AugAssign):
        target = stmt.target
        read = copy.deepcopy(target)
        for node in ast.walk(read):
            if hasattr(node, "ctx"):
                node.ctx = ast.Load()
        whole = ast.BinOp(left=read, op=stmt.op, right=stmt.value)
        parts = [text(target, env)] + stages(whole, env)
        result = _result(_target_names(target), after) if finished else None
        if result is not None and result != parts[-1]:
            parts.append(result)
        return _clip(" = ".join(parts))
    if isinstance(stmt, ast.Return):
        if stmt.value is None:
            return "return"
        parts = stages(stmt.value, env)
        ret = (step.get("ret") or {}).get("r")
        if step["event"] == "return" and ret and ret != parts[-1] and len(ret) <= 60:
            parts.append(ret)
        return _clip("return " + " = ".join(parts))
    if isinstance(stmt, (ast.If, ast.While)):
        test = stmt.test
        shown = stages(test, env)[-1] if not isinstance(test, ast.Name) else test.id
        if "branch" not in step:
            return _clip(shown)
        if isinstance(test, ast.Name) and not is_scalar(env.get(test.id)) and test.id in env:
            state = "is not empty" if step["branch"] else "is empty"
            return f"{test.id} {state}  →  {step['branch']}"
        return _clip(f"{shown}  →  {step['branch']}")
    if isinstance(stmt, ast.For):
        if not step.get("branch"):
            return f"no more items in {text(stmt.iter, env)}" if "branch" in step else None
        names = _target_names(stmt.target)
        result = _result(names, after)
        return _clip(f"{text(stmt.target, env)} = {result}") if result else None
    if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
        return _clip(stages(stmt.value, env)[-1])
    if isinstance(stmt, ast.Assert):
        return _clip("assert " + stages(stmt.test, env)[-1])
    return None
