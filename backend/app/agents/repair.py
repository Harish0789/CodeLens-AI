"""Repairer agent: turns diagnosed strategies into concrete candidate patches.

Each strategy is a *patch operator* that edits the source text (never the whole
file) so the learner sees a minimal diff.  Candidates are only proposals - the
Verifier executes every one of them before anything is shown as a fix.

For logic errors (wrong output, no crash) the Repairer performs a bounded
*generate-and-test search* over single-edit mutations of the program, with the
expected output as the goal test.
"""
from __future__ import annotations

import ast
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from ..analyzer.source import LOOP_NODES, SourceIndex
from ..execution.trace import focus_locals, quick_run


@dataclass
class Candidate:
    code: str
    title: str   # what was changed
    why: str     # why it should work


# ----------------------------------------------------------- text editing
def replace_span(source: str, line: int, col: int, end_line: int, end_col: int, new: str) -> str:
    """Replace a region given in AST coordinates (1-based lines, UTF-8 byte columns)."""
    lines = source.split("\n")
    first = lines[line - 1].encode("utf-8")
    last = lines[end_line - 1].encode("utf-8")
    lines[line - 1:end_line] = [first[:col].decode("utf-8") + new + last[end_col:].decode("utf-8")]
    return "\n".join(lines)


def replace_node(source: str, node: ast.AST, new: str) -> str:
    return replace_span(source, node.lineno, node.col_offset, node.end_lineno, node.end_col_offset, new)


def replace_between(source: str, left: ast.AST, right: ast.AST, new: str) -> str:
    """Replace the operator text that sits between two operand nodes."""
    return replace_span(source, left.end_lineno, left.end_col_offset, right.lineno, right.col_offset, new)


def indent_of(text: str) -> str:
    return text[: len(text) - len(text.lstrip())]


def wrap_statement(source: str, stmt: ast.stmt, header: str, else_lines: list[str] | None = None,
                   last: ast.stmt | None = None, footer: list[str] | None = None) -> str:
    """Indent ``stmt`` (up to ``last``) under ``header``; optional else / footer lines."""
    lines = source.split("\n")
    start, end = stmt.lineno, (last or stmt).end_lineno
    pad = indent_of(lines[start - 1])
    body = [("    " + ln) if ln.strip() else ln for ln in lines[start - 1:end]]
    block = [pad + header] + body
    if else_lines:
        block += [pad + "else:"] + [pad + "    " + ln for ln in else_lines]
    if footer:
        block += [pad + ln for ln in footer]
    lines[start - 1:end] = block
    return "\n".join(lines)


def insert_before(source: str, line: int, new_lines: list[str], pad: str | None = None) -> str:
    lines = source.split("\n")
    if pad is None:
        pad = indent_of(lines[line - 1]) if line <= len(lines) else ""
    lines[line - 1:line - 1] = [pad + ln for ln in new_lines]
    return "\n".join(lines)


def insert_after(source: str, line: int, new_lines: list[str], pad: str) -> str:
    lines = source.split("\n")
    lines[line:line] = [pad + ln for ln in new_lines]
    return "\n".join(lines)


SIMPLE = (ast.Assign, ast.AugAssign, ast.AnnAssign, ast.Expr)


class Repairer:
    def __init__(self, source: str, trace: dict | None, analysis: dict):
        self.source = source
        self.trace = trace
        self.analysis = analysis
        self.index = SourceIndex(source) if analysis["ok"] else None
        self.error_line = (trace or {}).get("error", {}) and trace["error"].get("line")
        steps = (trace or {}).get("steps") or []
        self.values = focus_locals(steps[-1]) if steps else {}
        self.stmt = self.index.stmt_at.get(self.error_line) if self.index and self.error_line else None

    def seg(self, node: ast.AST) -> str:
        return self.index.segment(node)

    def candidates(self, strategy: dict) -> list[Candidate]:
        handler = getattr(self, "fix_" + strategy["name"], None)
        if handler is None:
            return []
        try:
            found = handler(*strategy["args"]) or []
        except (IndexError, KeyError, AttributeError, TypeError, ValueError):
            return []  # an operator that does not apply simply proposes nothing
        return [c for c in found if c.code.strip() != self.source.strip()]

    def line_nodes(self) -> list[ast.AST]:
        if self.stmt is None:
            return []
        if isinstance(self.stmt, (ast.If, ast.While)):
            return list(ast.walk(self.stmt.test))
        if isinstance(self.stmt, ast.For):
            return list(ast.walk(self.stmt.iter))
        return list(ast.walk(self.stmt))

    # -------------------------------------------------------------- guards
    def _guard(self, condition: str, negated: str, message: str, title: str, why: str) -> list[Candidate]:
        stmt = self.stmt
        if isinstance(stmt, ast.Return):
            code = insert_before(self.source, stmt.lineno,
                                 [f"if {negated}:", f"    print({message})", "    return None"])
            return [Candidate(code, title, why + " The function returns early instead of crashing.")]
        if isinstance(stmt, SIMPLE):
            otherwise = [f"print({message})"]
            if isinstance(stmt, ast.Assign):
                # later lines may read the variable, so it must exist on both paths
                otherwise += [f"{t.id} = None" for t in stmt.targets if isinstance(t, ast.Name)]
            code = wrap_statement(self.source, stmt, f"if {condition}:", otherwise)
            return [Candidate(code, title, why)]
        return []

    def fix_guard_divisor(self, divisor: str) -> list[Candidate]:
        return self._guard(f"{divisor} != 0", f"{divisor} == 0", '"Cannot divide by zero"',
                           f"Check `{divisor}` before dividing",
                           f"The division now only happens when `{divisor}` is not 0; otherwise a "
                           f"clear message is printed.")

    def fix_guard_empty(self, seq: str) -> list[Candidate]:
        return self._guard(seq, f"not {seq}", f'"{seq} is empty"',
                           f"Check that `{seq}` is not empty first",
                           f"An empty list is treated as False, so `if {seq}:` runs the line only "
                           f"when there is at least one item.")

    def fix_guard_index(self, seq: str, idx: str) -> list[Candidate]:
        return self._guard(f"0 <= {idx} < len({seq})", f"not 0 <= {idx} < len({seq})",
                           f'"Index", {idx}, "is out of range"',
                           f"Check that `{idx}` is a valid index of `{seq}`",
                           f"Valid indexes run from 0 to len({seq}) - 1; the access now only "
                           f"happens inside that range.")

    def fix_guard_key(self, name: str, key: str) -> list[Candidate]:
        return self._guard(f"{key} in {name}", f"{key} not in {name}", f'"Key not found:", {key}',
                           f"Check that the key exists in `{name}`",
                           f"`{key} in {name}` is True only when the key was stored before.")

    def fix_guard_membership(self, seq: str, item: str) -> list[Candidate]:
        if not isinstance(self.stmt, SIMPLE):
            return []
        code = wrap_statement(self.source, self.stmt, f"if {item} in {seq}:")
        return [Candidate(code, f"Only remove `{item}` when it is in `{seq}`",
                          "`.remove()` raises ValueError for a missing item; the check avoids that.")]

    # ---------------------------------------------------------- range/loops
    def fix_range_start_one(self, loop_line: int) -> list[Candidate]:
        loop = self.index.stmt_at[loop_line]
        call = loop.iter
        if len(call.args) == 1:
            new = f"range(1, {self.seg(call.args[0])})"
        else:
            new = "range(1, " + ", ".join(self.seg(a) for a in call.args[1:]) + ")"
        code = replace_node(self.source, call, new)
        return [Candidate(code, f"Start the loop at 1: `{new}`",
                          f"`{self.seg(call)}` begins with 0; starting at 1 means the counter is "
                          f"never zero when it is used as a divisor.")]

    def fix_trim_range_stop(self, loop_line: int) -> list[Candidate]:
        loop = self.index.stmt_at[loop_line]
        call = loop.iter
        stop = call.args[0] if len(call.args) == 1 else call.args[1]
        seq_call = stop.left if isinstance(stop.left, ast.Call) else stop.right
        length = self.seg(seq_call)
        out = []
        starts_at_one = len(call.args) >= 2 and isinstance(call.args[0], ast.Constant) \
            and call.args[0].value == 1
        if starts_at_one:
            out.append(Candidate(replace_node(self.source, call, f"range({length})"),
                                 f"Loop over `range({length})`",
                                 f"Indexes start at 0, so `range({length})` visits every valid "
                                 f"index 0 … {length} - 1 exactly once."))
        out.append(Candidate(replace_node(self.source, stop, length),
                             f"Stop the loop at `{length}`",
                             f"`range` already stops one before its end value, so `{length}` is "
                             f"the right bound: the last index visited is {length} - 1."))
        return out

    def fix_lte_to_lt(self, loop_line: int) -> list[Candidate]:
        test = self.index.stmt_at[loop_line].test
        code = replace_between(self.source, test.left, test.comparators[0], " < ")
        return [Candidate(code, "Use `<` instead of `<=` in the loop condition",
                          "With `<` the loop stops when the index equals the length, which is "
                          "one past the last valid index.")]

    def fix_shrink_range(self, loop_line: int) -> list[Candidate]:
        loop = self.index.stmt_at[loop_line]
        if isinstance(loop, ast.For):
            stop = loop.iter.args[0] if len(loop.iter.args) == 1 else loop.iter.args[1]
        else:
            stop = loop.test.comparators[0]
        code = replace_node(self.source, stop, f"{self.seg(stop)} - 1")
        return [Candidate(code, f"Stop one element earlier: `{self.seg(stop)} - 1`",
                          "The body compares each element with the next one, so the loop must "
                          "stop at the second-to-last element.")]

    def fix_wrap_range(self, loop_line: int) -> list[Candidate]:
        loop = self.index.stmt_at[loop_line]
        new = f"range({self.seg(loop.iter)})"
        return [Candidate(replace_node(self.source, loop.iter, new), f"Loop over `{new}`",
                          f"`{new}` produces the numbers 0, 1, … up to {self.seg(loop.iter)} - 1.")]

    def fix_iterate_copy(self, seq: str, loop_line: int) -> list[Candidate]:
        loop = self.index.stmt_at[loop_line]
        return [Candidate(replace_node(self.source, loop.iter, f"{seq}[:]"),
                          f"Iterate over a copy: `{seq}[:]`",
                          f"`{seq}[:]` is a snapshot taken before the loop starts, so items added "
                          f"to `{seq}` inside the loop are not visited again.")]

    def fix_add_loop_update(self, var: str, loop_line: int, direction: str) -> list[Candidate]:
        loop = self.index.stmt_at[loop_line]
        last = loop.body[-1]
        pad = indent_of(self.index.line_text(loop.body[0].lineno))
        update = f"{var} += 1" if direction == "increase" else f"{var} -= 1"
        code = insert_after(self.source, last.end_lineno, [update], pad)
        return [Candidate(code, f"Add `{update}` at the end of the loop body",
                          f"Each pass through the loop now moves `{var}` one step towards the "
                          f"value that makes `{self.seg(loop.test)}` False, so the loop ends.")]

    def fix_flip_loop_update(self, var: str, loop_line: int) -> list[Candidate]:
        loop = self.index.stmt_at[loop_line]
        for node in ast.walk(loop):
            if isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name) \
                    and node.target.id == var and isinstance(node.op, (ast.Add, ast.Sub)):
                new = "-=" if isinstance(node.op, ast.Add) else "+="
                code = replace_between(self.source, node.target, node.value, f" {new} ")
                return [Candidate(code, f"Change the update of `{var}` to `{new}`",
                                  f"`{var}` now moves towards the value that ends the loop "
                                  f"instead of away from it.")]
            if (isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
                    and node.targets[0].id == var and isinstance(node.value, ast.BinOp)
                    and isinstance(node.value.op, (ast.Add, ast.Sub))):
                new = "-" if isinstance(node.value.op, ast.Add) else "+"
                code = replace_between(self.source, node.value.left, node.value.right, f" {new} ")
                return [Candidate(code, f"Change the update of `{var}` to use `{new}`",
                                  f"`{var}` now moves towards the value that ends the loop.")]
        return []

    # --------------------------------------------------------------- names
    def fix_rename(self, wrong: str, right: str) -> list[Candidate]:
        lines = self.source.split("\n")
        lines[self.error_line - 1] = re.sub(rf"\b{re.escape(wrong)}\b", right, lines[self.error_line - 1])
        return [Candidate("\n".join(lines), f"Rename `{wrong}` to `{right}` on line {self.error_line}",
                          f"`{right}` is the variable that actually exists; names must match "
                          f"exactly, letter for letter.")]

    def fix_init_variable(self, name: str, line: int) -> list[Candidate]:
        stmt = self.index.stmt_at[line]
        value = stmt.value
        if isinstance(stmt.op, ast.Mult):
            start = "1"
        elif isinstance(value, ast.JoinedStr) or (isinstance(value, ast.Constant) and isinstance(value.value, str)):
            start = '""'
        elif isinstance(value, ast.List):
            start = "[]"
        else:
            start = "0"
        anchor: ast.AST = stmt
        for anc in self.index.ancestors(stmt):
            if isinstance(anc, (ast.FunctionDef, ast.ClassDef)):
                break
            if isinstance(anc, LOOP_NODES):
                anchor = anc
        code = insert_before(self.source, anchor.lineno, [f"{name} = {start}"])
        return [Candidate(code, f"Give `{name}` the starting value {start} before line {anchor.lineno}",
                          f"`{name} {self.seg(stmt)[len(name):].split('=')[0].strip()}= …` needs an "
                          f"existing value to update; {start} is the neutral starting point.")]

    def fix_quote_word(self, name: str) -> list[Candidate]:
        lines = self.source.split("\n")
        lines[self.error_line - 1] = re.sub(rf"\b{re.escape(name)}\b", f'"{name}"',
                                            lines[self.error_line - 1], count=1)
        return [Candidate("\n".join(lines), f'Put quotes around {name}: "{name}"',
                          "Quotes turn the word into text (a string) instead of a variable name.")]

    def fix_declare_global(self, name: str, fn_line: int) -> list[Candidate]:
        fn = self.index.stmt_at[fn_line]
        first = fn.body[0]
        is_doc = isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) \
            and isinstance(first.value.value, str)
        pad = indent_of(self.index.line_text(first.lineno))
        if is_doc:
            code = insert_after(self.source, first.end_lineno, [f"global {name}"], pad)
        else:
            code = insert_before(self.source, first.lineno, [f"global {name}"], pad)
        return [Candidate(code, f"Declare `global {name}` inside `{fn.name}`",
                          f"`global {name}` tells Python that assignments in `{fn.name}` refer to "
                          f"the module-level `{name}` instead of creating a new local variable.")]

    # --------------------------------------------------------------- types
    def fix_convert_input(self, name: str, line: int) -> list[Candidate]:
        stmt = self.index.stmt_at[line]
        call = stmt.value
        text = self.values.get(name, {}).get("r", "").strip("'\"")
        order = ["float", "int"] if "." in text else ["int", "float"]
        out = []
        for conv in order:
            code = replace_node(self.source, call, f"{conv}({self.seg(call)})")
            out.append(Candidate(code, f"Convert the input on line {line} with `{conv}()`",
                                 f"input() returns text; `{conv}(…)` turns it into a number "
                                 f"so arithmetic and comparisons work."))
        return out

    def _kind(self, node: ast.AST) -> str:
        if isinstance(node, ast.JoinedStr):
            return "str"
        if isinstance(node, ast.Constant):
            return "str" if isinstance(node.value, str) else "num"
        if isinstance(node, ast.Name):
            t = self.values.get(node.id, {}).get("t", "unknown")
            return "str" if t == "str" else "num" if t in ("int", "float", "bool") else t
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in ("str", "input", "repr", "chr"):
                return "str"
            if node.func.id in ("len", "int", "float", "sum", "abs", "round", "max", "min", "ord"):
                return "num"
        if isinstance(node, ast.BinOp):
            left, right = self._kind(node.left), self._kind(node.right)
            if isinstance(node.op, ast.Add) and "str" in (left, right):
                return "str"
            if "num" in (left, right):
                return "num"
        return "unknown"

    def fix_wrap_str(self) -> list[Candidate]:
        targets = []
        for node in self.line_nodes():
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
                left, right = self._kind(node.left), self._kind(node.right)
                if left == "str" and right not in ("str",):
                    targets.append(node.right)
                elif right == "str" and left not in ("str",):
                    targets.append(node.left)
        targets = [t for t in targets if not isinstance(t, ast.BinOp) or self._kind(t) != "str"]
        if not targets:
            return []
        code = self.source
        for node in sorted(targets, key=lambda n: (n.lineno, n.col_offset), reverse=True):
            code = replace_node(code, node, f"str({self.seg(node)})")
        shown = ", ".join(f"`str({self.seg(t)})`" for t in targets)
        return [Candidate(code, f"Convert the number to text: {shown}",
                          "`+` can join two pieces of text; str() turns the number into text first.")]

    def fix_call_to_index(self, name: str) -> list[Candidate]:
        for node in self.line_nodes():
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == name \
                    and len(node.args) == 1:
                new = f"{name}[{self.seg(node.args[0])}]"
                return [Candidate(replace_node(self.source, node, new), f"Use square brackets: `{new}`",
                                  "Square brackets read an item from a list / string / dictionary; "
                                  "round brackets are for calling functions.")]
        return []

    def fix_add_return(self, fn_name: str) -> list[Candidate]:
        fn = self.index.functions()[fn_name]
        last = fn.body[-1]
        pad = indent_of(self.index.line_text(fn.body[0].lineno))
        if isinstance(last, ast.Expr) and not isinstance(last.value, ast.Call):
            code = replace_node(self.source, last, f"return {self.seg(last.value)}")
            return [Candidate(code, f"Return the computed value from `{fn_name}`",
                              "Without `return` the function's result is thrown away and the "
                              "caller receives None.")]
        name = None
        for node in ast.walk(fn):
            if isinstance(node, (ast.Assign, ast.AugAssign)):
                target = node.targets[0] if isinstance(node, ast.Assign) else node.target
                if isinstance(target, ast.Name):
                    name = target.id
        if name is None:
            return []
        code = insert_after(self.source, last.end_lineno, [f"return {name}"], pad)
        return [Candidate(code, f"Add `return {name}` at the end of `{fn_name}`",
                          f"`return {name}` hands the computed value back to the caller; without "
                          f"it the call evaluates to None.")]

    def fix_drop_inplace_assign(self, line: int) -> list[Candidate]:
        stmt = self.index.stmt_at[line]
        target, call = stmt.targets[0].id, stmt.value
        obj, method = self.seg(call.func.value), call.func.attr
        if target == obj:
            new = self.seg(call)
        elif method == "sort":
            new = f"{target} = sorted({obj})"
        elif method == "reverse":
            new = f"{target} = {obj}[::-1]"
        else:
            pad = indent_of(self.index.line_text(line))
            new = f"{self.seg(call)}\n{pad}{target} = {obj}"
        return [Candidate(replace_node(self.source, stmt, new),
                          f"Do not store the result of `.{method}()` on line {line}",
                          f"`.{method}()` changes the list itself and returns None, so the "
                          f"assignment replaced the list by None.")]

    def fix_replace_attr(self, attr: str, repl: str, mode: str) -> list[Candidate]:
        for node in self.line_nodes():
            call = isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr == attr
            if mode == "method" and isinstance(node, ast.Attribute) and node.attr == attr:
                lines = self.source.split("\n")
                lines[node.lineno - 1] = re.sub(rf"\.{re.escape(attr)}\b", "." + repl, lines[node.lineno - 1])
                return [Candidate("\n".join(lines), f"Use `.{repl}()` instead of `.{attr}()`",
                                  f"Python's name for this operation is `{repl}`.")]
            if mode == "function" and (call or (isinstance(node, ast.Attribute) and node.attr == attr)):
                target = node.func.value if call else node.value
                parent = self.index.parent.get(node)
                whole = parent if (not call and isinstance(parent, ast.Call) and parent.func is node) else node
                new = f"{repl}({self.seg(target)})"
                return [Candidate(replace_node(self.source, whole, new), f"Use `{new}`",
                                  f"In Python the length is obtained with the built-in function `{repl}()`.")]
            if mode == "operator" and call and node.args:
                new = f"{self.seg(node.args[0])} in {self.seg(node.func.value)}"
                return [Candidate(replace_node(self.source, node, new), f"Use `{new}`",
                                  "Membership is tested with the `in` operator.")]
        return []

    def fix_int_to_float(self) -> list[Candidate]:
        for node in self.line_nodes():
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "int":
                return [Candidate(replace_node(self.source, node.func, "float"),
                                  f"Use `float()` instead of `int()` on line {self.error_line}",
                                  "float() accepts text with a decimal point such as '3.5'; int() does not.")]
        return []

    def fix_try_except_value(self) -> list[Candidate]:
        stmt = self.stmt
        parent = self.index.parent.get(stmt)
        block = next((b for b in (getattr(parent, "body", []), getattr(parent, "orelse", []))
                      if isinstance(b, list) and stmt in b), None)
        if block is None or not isinstance(stmt, SIMPLE):
            return []
        code = wrap_statement(self.source, stmt, "try:", last=block[-1],
                              footer=["except ValueError:",
                                      '    print("Please enter a whole number")'])
        return [Candidate(code, "Handle invalid numbers with try / except ValueError",
                          "If the text cannot be converted, the `except` block prints a helpful "
                          "message instead of the program crashing.")]

    def fix_dict_get_update(self, name: str, line: int) -> list[Candidate]:
        stmt = self.index.stmt_at[line]
        if isinstance(stmt, ast.AugAssign):
            ops = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*"}
            key = self.seg(stmt.target.slice)
            value = stmt.value
            zero = '""' if isinstance(value, ast.Constant) and isinstance(value.value, str) else \
                "[]" if isinstance(value, ast.List) else "0"
            new = (f"{self.seg(stmt.target)} = {name}.get({key}, {zero}) "
                   f"{ops.get(type(stmt.op), '+')} {self.seg(value)}")
            code = replace_node(self.source, stmt, new)
        else:
            read = next(n for n in ast.walk(stmt.value) if isinstance(n, ast.Subscript)
                        and isinstance(n.value, ast.Name) and n.value.id == name)
            key = self.seg(read.slice)
            code = replace_node(self.source, read, f"{name}.get({key}, 0)")
        return [Candidate(code, f"Read the old value with `{name}.get({key}, 0)`",
                          f"`.get(key, 0)` returns 0 when the key is not there yet, so the first "
                          f"update starts from 0 instead of raising KeyError.")]

    # ----------------------------------------------------------- recursion
    def fix_shrink_argument(self, fn_name: str, line: int) -> list[Candidate]:
        fn = self.index.functions()[fn_name]
        param = fn.args.args[0].arg
        for node in ast.walk(fn):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == fn_name
                    and node.lineno == line and node.args and isinstance(node.args[0], ast.Name)):
                code = replace_node(self.source, node.args[0], f"{param} - 1")
                return [Candidate(code, f"Recurse on a smaller problem: `{fn_name}({param} - 1)`",
                                  f"Each call now receives a smaller `{param}`, so the recursion "
                                  f"moves towards the base case.")]
        return []

    def fix_add_base_case(self, fn_name: str) -> list[Candidate]:
        fn = self.index.functions()[fn_name]
        param = fn.args.args[0].arg
        value, limit = None, "0"
        for node in ast.walk(fn):
            if not (isinstance(node, ast.Return) and node.value is not None):
                continue
            calls = [n for n in ast.walk(node.value) if isinstance(n, ast.Call)
                     and isinstance(n.func, ast.Name) and n.func.id == fn_name]
            if not calls:
                continue
            expr = node.value
            if len(calls) >= 2:
                value, limit = param, "1"
            elif isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Mult):
                value, limit = "1", "1"
            elif isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
                value, limit = "0", "0"
            else:
                value = "None"
        new = [f"if {param} <= {limit}:", f"    return {value}" if value else "    return"]
        pad = indent_of(self.index.line_text(fn.body[0].lineno))
        code = insert_before(self.source, fn.body[0].lineno, new, pad)
        return [Candidate(code, f"Add a base case: `if {param} <= {limit}: return {value or ''}`".rstrip(),
                          f"The base case answers the smallest problem directly, without another "
                          f"call, which is what finally stops the recursion.")]

    def fix_flip_recursive_step(self, fn_name: str) -> list[Candidate]:
        fn = self.index.functions()[fn_name]
        for node in ast.walk(fn):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == fn_name:
                for arg in node.args:
                    if isinstance(arg, ast.BinOp) and isinstance(arg.op, ast.Add):
                        code = replace_between(self.source, arg.left, arg.right, " - ")
                        return [Candidate(code, f"Make the argument smaller: `{self.seg(arg.left)} - "
                                                f"{self.seg(arg.right)}`",
                                          "The argument must shrink on every call to reach the base case.")]
        return []

    def fix_widen_base_case(self, fn_name: str, line: int) -> list[Candidate]:
        test = self.index.stmt_at[line].test
        code = replace_between(self.source, test.left, test.comparators[0], " <= ")
        return [Candidate(code, f"Use `<=` in the base case on line {line}",
                          "`<=` also catches values that skip past the exact base value.")]

    # --------------------------------------------------------------- logic
    def fix_mutation_search(self) -> list[Candidate]:
        return []  # handled by search_logic_fix (needs the goal test)


# ------------------------------------------------------------------ syntax
REWRITES = [
    (r"\belse\s+if\b", "elif", "`else if` is written `elif` in Python"),
    (r"&&", "and", "Python spells the logical AND operator `and`"),
    (r"\|\|", "or", "Python spells the logical OR operator `or`"),
    (r"(\w+)\+\+", r"\1 += 1", "Python has no `++`; use `+= 1`"),
    (r"(\w+)--", r"\1 -= 1", "Python has no `--`; use `-= 1`"),
    (r"===", "==", "Python compares with `==`"),
    (r"\s*\{\s*$", ":", "Python starts a block with a colon, not `{`"),
    (r"\bthen\s*$", ":", "Python uses a colon instead of `then`"),
    (r";\s*$", "", "Python statements do not end with a semicolon"),
    (r"\bfunction\s+(\w+)", r"def \1", "Functions are defined with `def`"),
    (r"!(?!=)\s*(\w)", r"not \1", "Python spells logical NOT as `not`"),
]
BLOCK_START = re.compile(r"^\s*(if|elif|else|for|while|def|class|try|except|finally|with)\b")
PAIRS = {"(": ")", "[": "]", "{": "}"}


def _split_comment(line: str) -> tuple[str, str]:
    """Separate code from a trailing comment (ignores # inside quotes)."""
    quote = None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote and line[i - 1] != "\\":
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == "#":
            return line[:i].rstrip(), " " + line[i:]
    return line.rstrip(), ""


def _unclosed(line: str) -> str:
    stack, quote = [], None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote and line[i - 1] != "\\":
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch in PAIRS:
            stack.append(PAIRS[ch])
        elif ch in PAIRS.values() and stack and stack[-1] == ch:
            stack.pop()
    return "".join(reversed(stack))


def syntax_candidates(source: str, err: dict) -> list[Candidate]:
    """Candidate one-line repairs for a syntax error, most specific first."""
    lines = source.split("\n")
    n = err.get("line") or 1
    if not 0 < n <= len(lines):
        return []
    line = lines[n - 1]
    code_part, comment = _split_comment(line)
    kind = err.get("kind", "")
    out: list[Candidate] = []

    def propose(new_line: str | None, title: str, why: str, at: int = n) -> None:
        if new_line is not None and new_line != lines[at - 1]:
            copy = list(lines)
            copy[at - 1] = new_line
            out.append(Candidate("\n".join(copy), title, why))

    if kind == "missing-colon":
        propose(code_part + ":" + comment, f"Add the missing `:` at the end of line {n}",
                "A colon ends every block header (if / for / while / def / class / else).")
    if kind in ("unclosed-bracket", "invalid-syntax", "unterminated-string"):
        closers = _unclosed(code_part)
        if closers:
            propose(code_part + closers + comment, f"Close the open bracket on line {n} with `{closers}`",
                    "Every opening bracket needs a matching closing bracket.")
    if kind == "unmatched-bracket" and err.get("offset"):
        col = err["offset"] - 1
        propose(line[:col] + line[col + 1:], f"Remove the extra closing bracket on line {n}",
                "This closing bracket has no opening partner.")
    if kind == "unterminated-string":
        col = (err.get("offset") or 1) - 1
        quote = line[col] if col < len(line) and line[col] in "\"'" else '"'
        stripped = code_part.rstrip()
        if stripped.endswith(")"):
            propose(stripped[:-1] + quote + ")" + comment, f"Add the closing quote {quote} on line {n}",
                    "Text must start and end with the same quote character.")
        propose(stripped + quote + comment, f"Add the closing quote {quote} on line {n}",
                "Text must start and end with the same quote character.")
    if kind == "assign-in-condition":
        propose(re.sub(r"(?<![=!<>])=(?!=)", "==", line, count=1),
                f"Use `==` to compare on line {n}",
                "`=` stores a value; `==` asks whether two values are equal.")
    if kind == "print-statement":
        m = re.match(r"^(\s*)print\s+(.*)$", code_part)
        if m:
            propose(f"{m.group(1)}print({m.group(2)})" + comment, f"Add parentheses to print on line {n}",
                    "In Python 3, print is a function and is called with parentheses.")
    if kind == "missing-indent":
        header = next((lines[k] for k in range(n - 2, -1, -1) if lines[k].strip()), "")
        propose(indent_of(header) + "    " + line.lstrip(), f"Indent line {n}",
                "The body of a block must be indented further than its header.")
    if kind == "unexpected-indent":
        prev = next((lines[k] for k in range(n - 2, -1, -1) if lines[k].strip()), "")
        propose(indent_of(prev) + line.lstrip(), f"Remove the extra indentation on line {n}",
                "A line may only be indented more than the previous one right after a block header.")
    if kind == "bad-dedent":
        levels = sorted({len(indent_of(lines[k])) for k in range(n - 1) if lines[k].strip()})
        mine = len(indent_of(line))
        if levels:
            best = min(levels, key=lambda lv: (abs(lv - mine), -lv))
            propose(" " * best + line.lstrip(), f"Align line {n} with its block",
                    "All statements of one block must start in the same column.")
    if kind == "missing-comma" and err.get("offset"):
        start = err["offset"] - 1
        gap = re.search(r"\s+", line[start:])
        if gap:
            pos = start + gap.start()
            propose(line[:pos] + "," + line[pos:], f"Add the missing comma on line {n}",
                    "Values in a call or a list are separated by commas.")
    for pattern, repl, why in REWRITES:
        if re.search(pattern, code_part):
            fixed = re.sub(pattern, repl, code_part)
            if BLOCK_START.match(fixed) and not fixed.rstrip().endswith(":") and kind != "missing-colon":
                propose(fixed.rstrip() + ":" + comment, f"Rewrite line {n} in Python syntax", why)
            propose(fixed + comment, f"Rewrite line {n} in Python syntax", why)
    if BLOCK_START.match(code_part) and not code_part.endswith(":") and kind != "missing-colon":
        propose(code_part + ":" + comment, f"Add the missing `:` at the end of line {n}",
                "A colon ends every block header.")
    if n > 1 and kind in ("invalid-syntax", "unclosed-bracket"):
        prev_code, prev_comment = _split_comment(lines[n - 2])
        closers = _unclosed(prev_code)
        if closers:
            propose(prev_code + closers + prev_comment,
                    f"Close the open bracket on line {n - 1} with `{closers}`",
                    "The bracket opened on the previous line was never closed.", at=n - 1)
    return out


# ---------------------------------------------------- logic-error search
COMPARE_SWAPS = {ast.Lt: ["<=", ">"], ast.LtE: ["<", ">="], ast.Gt: [">=", "<"], ast.GtE: [">", "<="],
                 ast.Eq: ["!="], ast.NotEq: ["=="]}
ARITH_SWAPS = {ast.Add: ["-", "*"], ast.Sub: ["+"], ast.Mult: ["+", "/", "//"], ast.Div: ["//", "*"],
               ast.FloorDiv: ["/", "%"], ast.Mod: ["//"]}
AUG_SWAPS = {ast.Add: ["-=", "*="], ast.Sub: ["+="], ast.Mult: ["+="], ast.Div: ["//="],
             ast.FloorDiv: ["/="]}
MAX_MUTANTS = 140


def _shift(text: str, delta: int) -> str:
    """`n` -> `n + 1`, but a literal `5` -> `6`."""
    if re.fullmatch(r"-?\d+", text):
        return str(int(text) + delta)
    return f"{text} {'+' if delta > 0 else '-'} {abs(delta)}"


def mutants(source: str, index: SourceIndex, executed: set[int]) -> list[Candidate]:
    """Single-edit variants of the program, restricted to lines that actually ran."""
    out: list[Candidate] = []

    def add(code: str, line: int, before: str, after: str) -> None:
        if code != source:
            out.append(Candidate(code, f"Line {line}: change `{before}` to `{after}`",
                                 f"With `{after}` the program produces the expected output."))

    nodes = [n for n in ast.walk(index.tree) if getattr(n, "lineno", None) in executed]
    for node in nodes:  # boundaries and comparisons first: the most common logic slips
        if isinstance(node, ast.Compare) and len(node.ops) == 1:
            left, right = node.left, node.comparators[0]
            for op in COMPARE_SWAPS.get(type(node.ops[0]), []):
                add(replace_between(source, left, right, f" {op} "), node.lineno,
                    index.segment(node), f"{index.segment(left)} {op} {index.segment(right)}")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "range":
            args = [index.segment(a) for a in node.args]
            variants = []
            if len(args) == 1:
                variants = [f"range({_shift(args[0], 1)})", f"range(1, {_shift(args[0], 1)})",
                            f"range(1, {args[0]})", f"range({_shift(args[0], -1)})"]
            elif len(args) == 2:
                variants = [f"range({args[0]}, {_shift(args[1], 1)})",
                            f"range({args[0]}, {_shift(args[1], -1)})",
                            f"range({_shift(args[0], 1)}, {args[1]})",
                            f"range({_shift(args[0], -1)}, {args[1]})",
                            f"range({_shift(args[0], 1)}, {_shift(args[1], 1)})"]
            for new in variants:
                add(replace_node(source, node, new), node.lineno, index.segment(node), new)
    for node in nodes:
        if isinstance(node, ast.BinOp) and type(node.op) in ARITH_SWAPS:
            for op in ARITH_SWAPS[type(node.op)]:
                add(replace_between(source, node.left, node.right, f" {op} "), node.lineno,
                    index.segment(node), f"{index.segment(node.left)} {op} {index.segment(node.right)}")
        elif isinstance(node, ast.AugAssign) and type(node.op) in AUG_SWAPS:
            for op in AUG_SWAPS[type(node.op)]:
                add(replace_between(source, node.target, node.value, f" {op} "), node.lineno,
                    index.segment(node), f"{index.segment(node.target)} {op} {index.segment(node.value)}")
        elif isinstance(node, ast.BoolOp):
            word = "or" if isinstance(node.op, ast.And) else "and"
            first, second = node.values[0], node.values[1]
            add(replace_between(source, first, second, f" {word} "), node.lineno, index.segment(node),
                f"{index.segment(first)} {word} {index.segment(second)}")
        elif (isinstance(node, ast.Constant) and isinstance(node.value, int)
              and not isinstance(node.value, bool) and abs(node.value) < 1000):
            for new in dict.fromkeys([node.value + 1, node.value - 1, 0, 1]):
                if new != node.value:
                    add(replace_node(source, node, str(new)), node.lineno, str(node.value), str(new))
    seen, unique = set(), []
    for cand in out:
        if cand.code not in seen:
            seen.add(cand.code)
            unique.append(cand)
    return unique[:MAX_MUTANTS]


def search_logic_fix(source: str, index: SourceIndex, trace: dict, stdin: str, expected: str,
                     normalise, on_progress=None, seed: int | None = None,
                     files: dict | None = None) -> tuple[Candidate | None, int]:
    """Generate-and-test over single-edit mutants; the goal test is the expected output."""
    executed = {int(k) for k in trace["stats"]["line_counts"]}
    pool = [c for c in mutants(source, index, executed) if _parses(c.code)]
    target = normalise(expected)
    tested = 0

    def check(cand: Candidate) -> bool:
        result = quick_run(cand.code, stdin, deadline=3.0, seed=seed, files=files)
        return result["status"] == "ok" and normalise(result["stdout"]) == target

    with ThreadPoolExecutor(max_workers=6) as pool_exec:
        for start in range(0, len(pool), 12):
            batch = pool[start:start + 12]
            results = list(pool_exec.map(check, batch))
            tested += len(batch)
            if on_progress:
                on_progress(tested, len(pool))
            for cand, ok in zip(batch, results):
                if ok:
                    return cand, tested
    return None, tested


def _parses(code: str) -> bool:
    try:
        ast.parse(code)
        return True
    except SyntaxError:
        return False
