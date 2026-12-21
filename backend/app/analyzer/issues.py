"""Pre-execution error analysis: issues that can be found without running the code.

Every check is a small function that appends ``Issue`` dictionaries:
    {"severity": "error" | "warning" | "info", "code": str, "line": int,
     "message": str, "hint": str}
"""
from __future__ import annotations

import ast
import builtins
import difflib

from .source import LOOP_NODES, SourceIndex

BUILTINS = set(dir(builtins))
COMMONLY_SHADOWED = {"list", "dict", "set", "str", "int", "float", "sum", "max", "min", "len",
                     "input", "print", "id", "type", "range", "sorted", "map", "filter", "next",
                     "abs", "all", "any", "tuple", "bool", "object", "open", "format", "iter"}
SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
NUMERIC = {"int", "float"}


def walk_scope(node: ast.AST):
    """Like ast.walk but does not enter nested function / class / lambda bodies."""
    stack = list(ast.iter_child_nodes(node))
    while stack:
        current = stack.pop()
        yield current
        if isinstance(current, SCOPE_NODES):
            # Decorators and default values belong to the enclosing scope.
            for dec in getattr(current, "decorator_list", []):
                stack.append(dec)
            args = getattr(current, "args", None)
            if args is not None:
                stack.extend(args.defaults)
                stack.extend(d for d in args.kw_defaults if d is not None)
            continue
        stack.extend(ast.iter_child_nodes(current))


def bound_in_scope(node: ast.AST) -> set[str]:
    """Names created directly in the scope of ``node`` (module or function)."""
    names: set[str] = set()
    for child in walk_scope(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(child.name)
        elif isinstance(child, ast.Import):
            names.update((a.asname or a.name).split(".")[0] for a in child.names)
        elif isinstance(child, ast.ImportFrom):
            names.update(a.asname or a.name for a in child.names)
        elif isinstance(child, ast.Name) and isinstance(child.ctx, (ast.Store, ast.Del)):
            names.add(child.id)
        elif isinstance(child, ast.ExceptHandler) and child.name:
            names.add(child.name)
        elif isinstance(child, (ast.Global, ast.Nonlocal)):
            names.update(child.names)
        elif isinstance(child, (ast.MatchAs, ast.MatchStar)) and child.name:
            names.add(child.name)
    return names


def params_of(fn: ast.AST) -> list[str]:
    args = fn.args
    names = [a.arg for a in args.posonlyargs + args.args + args.kwonlyargs]
    if args.vararg:
        names.append(args.vararg.arg)
    if args.kwarg:
        names.append(args.kwarg.arg)
    return names


def static_type(value: ast.AST, known: dict[str, str | None]) -> str | None:
    """Very small type inference for literals and obvious conversions."""
    if isinstance(value, ast.Constant):
        return None if value.value is None else type(value.value).__name__
    if isinstance(value, ast.JoinedStr):
        return "str"
    if isinstance(value, (ast.List, ast.ListComp)):
        return "list"
    if isinstance(value, (ast.Dict, ast.DictComp)):
        return "dict"
    if isinstance(value, ast.Call) and isinstance(value.func, ast.Name):
        return {"int": "int", "len": "int", "round": "int", "float": "float", "str": "str",
                "input": "input", "list": "list", "dict": "dict", "abs": "int", "sum": "int",
                "ord": "int"}.get(value.func.id)
    if isinstance(value, ast.Name):
        return known.get(value.id)
    if isinstance(value, ast.BinOp):
        left, right = static_type(value.left, known), static_type(value.right, known)
        if left in NUMERIC and right in NUMERIC:
            return "float" if "float" in (left, right) or isinstance(value.op, ast.Div) else "int"
        if left == "str" and right == "str" and isinstance(value.op, ast.Add):
            return "str"
    return None


class IssueFinder:
    def __init__(self, index: SourceIndex):
        self.index = index
        self.tree = index.tree
        self.issues: list[dict] = []
        self.functions = index.functions()
        self.module_names = bound_in_scope(self.tree)
        augmented = {n.target for n in ast.walk(self.tree) if isinstance(n, ast.AugAssign)}
        self.plain_bound = {n.id for n in walk_scope(self.tree)
                            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
                            and n not in augmented}
        self.plain_bound |= self.module_names - {
            n.id for n in walk_scope(self.tree) if isinstance(n, ast.Name)}
        self.loaded = {n.id for n in ast.walk(self.tree)
                       if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
        self.loaded |= {n.target.id for n in ast.walk(self.tree)
                        if isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Name)}
        self.types = self._infer_types()
        self._seen: set[tuple] = set()

    def add(self, severity: str, code: str, line: int, message: str, hint: str = "") -> None:
        key = (code, line, message)
        if key not in self._seen:
            self._seen.add(key)
            self.issues.append({"severity": severity, "code": code, "line": line,
                                "message": message, "hint": hint})

    def run(self) -> list[dict]:
        self.check_names()
        self.check_use_before_assignment()
        self.check_unused()
        for node in ast.walk(self.tree):
            if isinstance(node, ast.While):
                self.check_while(node)
            elif isinstance(node, ast.For):
                self.check_for(node)
            elif isinstance(node, ast.BinOp):
                self.check_binop(node)
            elif isinstance(node, ast.Compare):
                self.check_compare(node)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.check_function(node)
            elif isinstance(node, ast.ExceptHandler) and node.type is None:
                self.add("info", "bare-except", node.lineno,
                         "A bare `except:` catches every error, even ones you did not expect.",
                         "Name the error you expect, e.g. `except ValueError:`.")
            elif isinstance(node, ast.Call):
                self.check_call(node)
            elif isinstance(node, ast.Expr):
                self.check_expression_statement(node)
            if isinstance(node, (ast.If, ast.While, ast.IfExp)):
                self.check_condition(node.test)
            body = getattr(node, "body", None)
            if isinstance(body, list):
                for block in (body, getattr(node, "orelse", []), getattr(node, "finalbody", [])):
                    if isinstance(block, list):
                        self.check_unreachable(block)
        self.check_shadowing()
        order = {"error": 0, "warning": 1, "info": 2}
        self.issues.sort(key=lambda i: (order[i["severity"]], i["line"]))
        return self.issues

    # ------------------------------------------------------------- typing
    def _infer_types(self) -> dict[str, str | None]:
        seen: dict[str, set] = {}
        known: dict[str, str | None] = {}
        for _ in range(2):  # second pass resolves names assigned from other names
            seen.clear()
            for node in ast.walk(self.tree):
                if isinstance(node, ast.Assign):
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            seen.setdefault(target.id, set()).add(static_type(node.value, known))
                elif isinstance(node, ast.For) and isinstance(node.target, ast.Name):
                    it = node.iter
                    is_range = isinstance(it, ast.Call) and isinstance(it.func, ast.Name) \
                        and it.func.id == "range"
                    seen.setdefault(node.target.id, set()).add("int" if is_range else None)
                elif isinstance(node, ast.arg):
                    seen.setdefault(node.arg, set()).add(None)
            known = {name: (next(iter(kinds)) if len(kinds) == 1 else None)
                     for name, kinds in seen.items()}
        return known

    # -------------------------------------------------------------- names
    def check_names(self) -> None:
        self._check_scope(self.tree, [])

    def _check_scope(self, scope: ast.AST, outer: list[set[str]]) -> None:
        if isinstance(scope, ast.Module):
            local = self.module_names
        else:
            local = bound_in_scope(scope) | (set(params_of(scope)) if hasattr(scope, "args") else set())
        visible = set().union(*outer, local, self.module_names) if outer else local | self.module_names
        for node in walk_scope(scope):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                if node.id not in visible and node.id not in BUILTINS:
                    guess = difflib.get_close_matches(node.id, sorted(visible | BUILTINS), n=1, cutoff=0.7)
                    hint = f"Did you mean `{guess[0]}`?" if guess else \
                        "Create the variable before using it, or put quotes around it if it is text."
                    self.add("error", "undefined-name", node.lineno,
                             f"`{node.id}` is used but never defined (NameError when this line runs).", hint)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                # Class bodies are not visible from the methods defined inside them.
                chain = outer if isinstance(scope, ast.ClassDef) else outer + [local]
                self._check_scope(node, chain)
            elif isinstance(node, ast.ClassDef):
                self._check_scope(node, outer + [local])

    def check_use_before_assignment(self) -> None:
        reported: set[str] = set()

        def loads(node: ast.AST, defined: set[str]) -> None:
            # names bound *inside* the expression: comprehension variables, lambda arguments
            inner = {t.id for n in ast.walk(node) if isinstance(n, (ast.comprehension, ast.NamedExpr))
                     for t in ast.walk(n.target) if isinstance(t, ast.Name)}
            inner |= {a.arg for n in ast.walk(node) if isinstance(n, ast.Lambda) for a in n.args.args}
            for n in ast.walk(node):
                name = None
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
                    name = n.id
                elif isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Name):
                    name = n.target.id
                if (name and name not in defined and name not in inner and name not in BUILTINS
                        and name in self.module_names and name not in reported):
                    reported.add(name)
                    if name not in self.plain_bound:
                        others = sorted(self.plain_bound - {name})
                        guess = difflib.get_close_matches(name, others, n=1, cutoff=0.7)
                        hint = (f"Did you mean `{guess[0]}`? Otherwise give `{name}` a starting value first."
                                if guess else f"Give `{name}` a starting value (for example `{name} = 0`) "
                                              f"above line {n.lineno}.")
                        self.add("error", "undefined-name", n.lineno,
                                 f"`{name}` is updated here but was never given a starting value "
                                 f"(NameError when this line runs).", hint)
                        continue
                    self.add("warning", "used-before-assignment", n.lineno,
                             f"`{name}` is used here before any value has been assigned to it.",
                             f"Give `{name}` a starting value above line {n.lineno}.")

        def stores(node: ast.AST) -> set[str]:
            return {n.id for n in ast.walk(node)
                    if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}

        def flow(stmts: list[ast.stmt], defined: set[str]) -> set[str]:
            for stmt in stmts:
                if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    defined.add(stmt.name)
                elif isinstance(stmt, ast.If):
                    loads(stmt.test, defined)
                    defined |= stores(stmt.test)
                    defined |= flow(stmt.body, set(defined)) | flow(stmt.orelse, set(defined))
                elif isinstance(stmt, (ast.For, ast.AsyncFor)):
                    loads(stmt.iter, defined)
                    defined |= stores(stmt.target)
                    defined |= flow(stmt.body, set(defined))
                    defined |= flow(stmt.orelse, set(defined))
                elif isinstance(stmt, ast.While):
                    loads(stmt.test, defined)
                    defined |= flow(stmt.body, set(defined))
                    defined |= flow(stmt.orelse, set(defined))
                elif isinstance(stmt, ast.Try):
                    defined |= flow(stmt.body, set(defined))
                    for handler in stmt.handlers:
                        scope = set(defined) | ({handler.name} if handler.name else set())
                        defined |= flow(handler.body, scope)
                    defined |= flow(stmt.orelse, set(defined))
                    defined |= flow(stmt.finalbody, set(defined))
                elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                    for item in stmt.items:
                        loads(item.context_expr, defined)
                        if item.optional_vars is not None:
                            defined |= stores(item.optional_vars)
                    defined |= flow(stmt.body, defined)
                elif isinstance(stmt, ast.Import):
                    defined |= {(a.asname or a.name).split(".")[0] for a in stmt.names}
                elif isinstance(stmt, ast.ImportFrom):
                    defined |= {a.asname or a.name for a in stmt.names}
                else:
                    loads(stmt, defined)
                    defined |= stores(stmt)
            return defined

        flow(self.tree.body, set())

    def check_unused(self) -> None:
        first_assignment: dict[str, int] = {}
        for node in ast.walk(self.tree):
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    if isinstance(target, ast.Name):
                        first_assignment.setdefault(target.id, node.lineno)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    name = (alias.asname or alias.name).split(".")[0]
                    if name not in self.loaded and name != "*":
                        self.add("info", "unused-import", node.lineno,
                                 f"`{name}` is imported but never used.", "Remove the import.")
        for name, line in first_assignment.items():
            if name not in self.loaded and not name.startswith("_"):
                self.add("info", "unused-variable", line,
                         f"`{name}` is assigned but its value is never used.",
                         f"Did you forget to print or return `{name}`?")

    def check_shadowing(self) -> None:
        for node in ast.walk(self.tree):
            name, line = None, getattr(node, "lineno", 0)
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                name = node.id
            elif isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                name = node.name
            elif isinstance(node, ast.arg):
                name = node.arg
            if name in COMMONLY_SHADOWED:
                self.add("warning", "shadowed-builtin", line,
                         f"`{name}` is the name of a built-in; reusing it hides the built-in `{name}()`.",
                         f"Pick another name, e.g. `{name}_value` or `my_{name}`.")

    # -------------------------------------------------------------- loops
    def _body_nodes(self, body: list[ast.stmt]):
        for stmt in body:
            yield from ast.walk(stmt)

    def _exits(self, body: list[ast.stmt]) -> bool:
        """True if the body can leave the enclosing loop (break / return / raise / exit)."""
        stack = list(body)
        while stack:
            node = stack.pop()
            if isinstance(node, (ast.Break, ast.Return, ast.Raise)):
                return True
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                    and node.func.id in ("exit", "quit"):
                return True
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr == "exit":
                return True
            if isinstance(node, LOOP_NODES):
                # a break inside a nested loop only leaves that loop
                stack.extend(n for s in node.body + node.orelse for n in ast.walk(s)
                             if isinstance(n, (ast.Return, ast.Raise)))
                continue
            if isinstance(node, SCOPE_NODES):
                continue
            stack.extend(ast.iter_child_nodes(node))
        return False

    def _modified(self, body: list[ast.stmt]) -> set[str]:
        changed: set[str] = set()
        for node in self._body_nodes(body):
            if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
                changed.add(node.id)
            elif isinstance(node, (ast.Subscript, ast.Attribute)) and isinstance(node.ctx, (ast.Store, ast.Del)):
                base = node.value
                while isinstance(base, (ast.Subscript, ast.Attribute)):
                    base = base.value
                if isinstance(base, ast.Name):
                    changed.add(base.id)
            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                    changed.add(node.func.value.id)  # x.pop(), x.append(...)
                if isinstance(node.func, ast.Name) and node.func.id not in BUILTINS:
                    # a user function may mutate what it is given; built-ins such as print do not
                    changed.update(arg.id for arg in node.args if isinstance(arg, ast.Name))
                if isinstance(node.func, ast.Name) and node.func.id in self.functions:
                    for sub in ast.walk(self.functions[node.func.id]):
                        if isinstance(sub, ast.Global):
                            changed.update(sub.names)
        return changed

    def check_while(self, node: ast.While) -> None:
        test = node.test
        always = isinstance(test, ast.Constant) and bool(test.value)
        exits = self._exits(node.body)
        if always:
            if not exits:
                self.add("warning", "infinite-loop", node.lineno,
                         "`while True` has no `break` or `return`, so this loop can never end.",
                         "Add a condition with `break`, or loop on a condition that becomes False.")
            return
        names = {n.id for n in ast.walk(test) if isinstance(n, ast.Name)} - BUILTINS
        has_call = any(isinstance(n, ast.Call) for n in ast.walk(test))
        if names and not has_call and not exits and not (names & self._modified(node.body)):
            listed = ", ".join(f"`{n}`" for n in sorted(names))
            self.add("warning", "loop-no-progress", node.lineno,
                     f"The loop condition `{self.index.segment(test)}` depends on {listed}, "
                     f"but the loop body never changes it - the loop may never end.",
                     "Update the loop variable inside the body (for example `i += 1`).")
        # while i <= len(xs): ... xs[i]
        if isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], ast.LtE):
            seq = self._len_target(test.comparators[0])
            if seq and isinstance(test.left, ast.Name) and self._indexes(node.body, seq, test.left.id):
                self.add("warning", "off-by-one", node.lineno,
                         f"`{test.left.id} <= len({seq})` lets `{test.left.id}` reach len({seq}), "
                         f"which is one past the last valid index.",
                         f"Use `<` instead of `<=`: valid indexes are 0 … len({seq}) - 1.")

    @staticmethod
    def _len_target(node: ast.AST) -> str | None:
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "len"
                and node.args and isinstance(node.args[0], ast.Name)):
            return node.args[0].id
        return None

    def _indexes(self, body: list[ast.stmt], seq: str, var: str, offset: bool = False) -> ast.Subscript | None:
        for node in self._body_nodes(body):
            if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == seq:
                idx = node.slice
                if not offset and isinstance(idx, ast.Name) and idx.id == var:
                    return node
                if (offset and isinstance(idx, ast.BinOp) and isinstance(idx.op, ast.Add)
                        and isinstance(idx.left, ast.Name) and idx.left.id == var
                        and isinstance(idx.right, ast.Constant) and isinstance(idx.right.value, int)
                        and idx.right.value > 0):
                    return node
        return None

    def check_for(self, node: ast.For) -> None:
        it = node.iter
        # mutating the list that is being iterated
        if isinstance(it, ast.Name):
            for sub in self._body_nodes(node.body):
                if (isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute)
                        and isinstance(sub.func.value, ast.Name) and sub.func.value.id == it.id
                        and sub.func.attr in ("remove", "pop", "append", "insert", "clear")):
                    self.add("warning", "mutate-while-iterating", sub.lineno,
                             f"`{it.id}.{sub.func.attr}()` changes `{it.id}` while the loop is iterating over it; "
                             f"items can be skipped or the loop may never end.",
                             f"Iterate over a copy (`for x in {it.id}[:]`) or build a new list.")
        if not (isinstance(it, ast.Call) and isinstance(it.func, ast.Name) and it.func.id == "range"
                and it.args and isinstance(node.target, ast.Name)):
            return
        var, stop = node.target.id, it.args[0] if len(it.args) == 1 else it.args[1]
        if isinstance(stop, ast.BinOp) and isinstance(stop.op, ast.Add):
            seq = self._len_target(stop.left) or self._len_target(stop.right)
            if seq and self._indexes(node.body, seq, var):
                self.add("warning", "off-by-one", node.lineno,
                         f"`{self.index.segment(it)}` lets `{var}` reach len({seq}), "
                         f"one past the last valid index of `{seq}`.",
                         f"Use `range(len({seq}))`: valid indexes are 0 … len({seq}) - 1.")
        seq = self._len_target(stop)
        if seq:
            hit = self._indexes(node.body, seq, var, offset=True)
            if hit is not None:
                self.add("warning", "off-by-one", hit.lineno,
                         f"`{self.index.segment(hit)}` reads past the end of `{seq}` on the last iteration.",
                         f"Loop over `range(len({seq}) - 1)` when you look one element ahead.")

    # -------------------------------------------------------- expressions
    def check_binop(self, node: ast.BinOp) -> None:
        if isinstance(node.op, (ast.Div, ast.FloorDiv, ast.Mod)):
            right = node.right
            if isinstance(right, ast.Constant) and right.value == 0 and not isinstance(right.value, bool):
                self.add("error", "division-by-zero", node.lineno,
                         f"`{self.index.segment(node)}` divides by zero (ZeroDivisionError).",
                         "Division by zero is undefined; check the divisor first.")
            elif isinstance(right, ast.Name) and self._only_value(right.id) == 0:
                self.add("warning", "division-by-zero", node.lineno,
                         f"`{right.id}` is 0 when `{self.index.segment(node)}` runs, so this divides by zero.",
                         f"Check `if {right.id} != 0:` before dividing.")
        if isinstance(node.op, ast.Add):
            left, right = static_type(node.left, self.types), static_type(node.right, self.types)
            if {left, right} & {"str"} and {left, right} & NUMERIC:
                self.add("warning", "str-plus-number", node.lineno,
                         f"`{self.index.segment(node)}` adds text and a number (TypeError).",
                         "Convert the number with str(), or use an f-string: f\"Total: {value}\".")
        if isinstance(node.op, (ast.Add, ast.Sub, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow)):
            for side, other in ((node.left, node.right), (node.right, node.left)):
                if (isinstance(side, ast.Name) and self.types.get(side.id) == "input"
                        and static_type(other, self.types) in NUMERIC):
                    self._input_issue(side.id, node.lineno)

    def _input_issue(self, name: str, line: int) -> None:
        self.add("warning", "input-is-string", line,
                 f"`{name}` holds text, because input() always returns a string; "
                 f"using it as a number here fails.",
                 f"Convert when reading: `{name} = int(input(...))`.")

    def _only_value(self, name: str):
        values = []
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name
                                                    for t in node.targets):
                values.append(node.value.value if isinstance(node.value, ast.Constant) else object())
            elif isinstance(node, (ast.AugAssign, ast.For, ast.NamedExpr)):
                target = node.target
                if isinstance(target, ast.Name) and target.id == name:
                    values.append(object())
            elif isinstance(node, ast.arg) and node.arg == name:
                values.append(object())
        return values[0] if len(values) == 1 else None

    def check_compare(self, node: ast.Compare) -> None:
        for op, right in zip(node.ops, node.comparators):
            if isinstance(op, (ast.Eq, ast.NotEq)) and isinstance(right, ast.Constant) and right.value is None:
                self.add("info", "none-comparison", node.lineno,
                         "Comparing with None using `==` works, but `is None` is the correct idiom.",
                         "Write `x is None` or `x is not None`.")
            if isinstance(op, (ast.Is, ast.IsNot)) and isinstance(right, ast.Constant) \
                    and isinstance(right.value, (int, str)) and not isinstance(right.value, bool):
                self.add("warning", "is-literal", node.lineno,
                         "`is` compares identity, not value; with numbers or text it gives surprising results.",
                         "Use `==` to compare values.")
            if isinstance(op, (ast.Lt, ast.LtE, ast.Gt, ast.GtE)):
                for side, other in ((node.left, right), (right, node.left)):
                    if (isinstance(side, ast.Name) and self.types.get(side.id) == "input"
                            and static_type(other, self.types) in NUMERIC):
                        self._input_issue(side.id, node.lineno)

    def check_condition(self, test: ast.AST) -> None:
        if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.Or):
            for value in test.values[1:]:
                if isinstance(value, ast.Constant) and value.value and not isinstance(value.value, bool):
                    self.add("warning", "always-true-condition", test.lineno,
                             f"`{self.index.segment(test)}` is always True, because "
                             f"`{self.index.segment(value)}` on its own counts as True.",
                             "Repeat the comparison: `x == 1 or x == 2`, or use `x in (1, 2)`.")

    def check_expression_statement(self, node: ast.Expr) -> None:
        value = node.value
        if isinstance(value, ast.Compare):
            self.add("warning", "useless-comparison", node.lineno,
                     f"`{self.index.segment(value)}` compares two values and throws the result away.",
                     "Use a single `=` to assign.")
        elif isinstance(value, (ast.Name, ast.Attribute)):
            text = self.index.segment(value)
            callable_name = isinstance(value, ast.Name) and (value.id in self.functions or value.id in BUILTINS)
            if callable_name or isinstance(value, ast.Attribute):
                self.add("warning", "missing-call", node.lineno,
                         f"`{text}` on its own does nothing - the function is not called.",
                         f"Add parentheses: `{text}()`.")

    def check_call(self, node: ast.Call) -> None:
        func = node.func
        if isinstance(func, ast.Name) and func.id == "range":
            for arg in node.args:
                if isinstance(arg, ast.Name) and self.types.get(arg.id) == "input":
                    self._input_issue(arg.id, node.lineno)
        if not (isinstance(func, ast.Name) and func.id in self.functions):
            return
        fn = self.functions[func.id]
        if isinstance(self.index.parent.get(fn), ast.ClassDef):
            return  # methods are called through an object
        args = fn.args
        if args.vararg or args.kwarg or any(isinstance(a, ast.Starred) for a in node.args) \
                or any(k.arg is None for k in node.keywords):
            return
        total = len(args.posonlyargs) + len(args.args)
        required = total - len(args.defaults)
        given = len(node.args) + len(node.keywords)
        if given < required or len(node.args) > total:
            expected = str(total) if required == total else f"{required} to {total}"
            self.add("error", "arg-count", node.lineno,
                     f"`{func.id}()` expects {expected} argument(s) but is called with {given} (TypeError).",
                     f"Match the call to the definition on line {fn.lineno}: "
                     f"`def {fn.name}({', '.join(params_of(fn))})`.")

    # ---------------------------------------------------------- functions
    def check_function(self, fn: ast.FunctionDef) -> None:
        args = fn.args
        for default in args.defaults + [d for d in args.kw_defaults if d is not None]:
            if isinstance(default, (ast.List, ast.Dict, ast.Set)):
                self.add("warning", "mutable-default", fn.lineno,
                         f"`{fn.name}` uses a mutable default argument; it is created once and shared by every call.",
                         "Use `None` as the default and create the list / dict inside the function.")
        own = [n for n in walk_scope(fn)]
        returns = [n for n in own if isinstance(n, ast.Return)]
        with_value = [r for r in returns if r.value is not None]
        self_calls = [n for n in own if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                      and n.func.id == fn.name]
        if self_calls:
            has_branch = any(isinstance(n, (ast.If, ast.IfExp, ast.While, ast.Try, ast.Match)) for n in own)
            if not has_branch:
                self.add("warning", "no-base-case", fn.lineno,
                         f"`{fn.name}` calls itself on every path - there is no base case to stop the recursion.",
                         "Add an `if` that returns directly for the smallest input.")
            params = [a.arg for a in args.args]
            for call in self_calls:
                same = (len(call.args) == len(params) and params and not call.keywords
                        and all(isinstance(a, ast.Name) and a.id == p for a, p in zip(call.args, params)))
                if same and not self._params_change(fn, params):
                    self.add("warning", "recursion-no-progress", call.lineno,
                             f"`{self.index.segment(call)}` passes the same argument again, so the "
                             f"recursion never gets closer to the base case.",
                             f"Call it with a smaller problem, e.g. `{fn.name}({params[0]} - 1)`.")
        if with_value and not self._always_returns(fn.body):
            self.add("info", "missing-return", fn.lineno,
                     f"Some paths through `{fn.name}` end without `return`, so they return None.",
                     "Make sure every branch returns a value.")
        if not with_value:
            for call in ast.walk(self.tree):
                if (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                        and call.func.id == fn.name and call not in self_calls
                        and not isinstance(self.index.parent.get(call), ast.Expr)
                        and not isinstance(self.index.parent.get(fn), ast.ClassDef)):
                    self.add("warning", "no-return-value", fn.lineno,
                             f"`{fn.name}` never returns a value, but line {call.lineno} uses its result "
                             f"(which will be None).",
                             f"Add a `return` statement at the end of `{fn.name}`.")
                    break
        # assigning to a module-level name makes it local -> UnboundLocalError
        declared = {name for n in own if isinstance(n, (ast.Global, ast.Nonlocal)) for name in n.names}
        params = set(params_of(fn))
        first_store: dict[str, int] = {}
        for n in own:
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                first_store[n.id] = min(first_store.get(n.id, n.lineno), n.lineno)
        for n in own:
            name = None
            if isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Name):
                name = n.target.id
            elif isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
                name = n.id
            if (name and name in first_store and name in self.module_names and name not in declared
                    and name not in params and n.lineno <= first_store[name]
                    and (isinstance(n, ast.AugAssign) or n.lineno < first_store[name])):
                self.add("warning", "unbound-local", n.lineno,
                         f"`{name}` is assigned inside `{fn.name}`, which makes it a local variable, "
                         f"but it is read before that assignment (UnboundLocalError).",
                         f"Add `global {name}` at the top of `{fn.name}`, or pass it as a parameter.")

    @staticmethod
    def _params_change(fn: ast.FunctionDef, params: list[str]) -> bool:
        for node in walk_scope(fn):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and node.id in params:
                return True
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and isinstance(node.func.value, ast.Name) and node.func.value.id in params:
                return True
        return False

    def _always_returns(self, body: list[ast.stmt]) -> bool:
        if not body:
            return False
        last = body[-1]
        if isinstance(last, (ast.Return, ast.Raise)):
            return True
        if isinstance(last, ast.If):
            return bool(last.orelse) and self._always_returns(last.body) and self._always_returns(last.orelse)
        if isinstance(last, ast.While):
            return isinstance(last.test, ast.Constant) and bool(last.test.value)
        if isinstance(last, ast.Try):
            return self._always_returns(last.finalbody) or (
                self._always_returns(last.body)
                and all(self._always_returns(h.body) for h in last.handlers))
        if isinstance(last, (ast.With, ast.AsyncWith)):
            return self._always_returns(last.body)
        return False

    def check_unreachable(self, block: list[ast.stmt]) -> None:
        for stmt, following in zip(block, block[1:]):
            if isinstance(stmt, (ast.Return, ast.Break, ast.Continue, ast.Raise)):
                word = type(stmt).__name__.lower()
                self.add("warning", "unreachable-code", following.lineno,
                         f"This line can never run: it comes right after `{word}` on line {stmt.lineno}.",
                         "Move it before the statement above, or remove it.")
                break


def find_issues(index: SourceIndex) -> list[dict]:
    return IssueFinder(index).run()
