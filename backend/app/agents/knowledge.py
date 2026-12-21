"""Knowledge-based diagnosis: percepts -> facts -> forward chaining -> strategies.

The Diagnoser agent is a classic knowledge-based agent:

1. *Perceive*: turn the static analysis and the execution trace into facts
   such as ``("divisor_is_loop_var", "i", 2)`` or ``("stuck_var", "i", 3)``.
2. *Infer*: apply IF-THEN rules by forward chaining until no new fact appears.
3. *Decide*: the derived ``("strategy", name, priority, ...)`` facts tell the
   Repairer which fixes are worth trying, best first.

Every rule that fires is reported to the learner with its justification.
"""
from __future__ import annotations

import ast
import builtins
import difflib
import re
from dataclasses import dataclass

from ..analyzer.issues import bound_in_scope
from ..analyzer.source import SourceIndex
from ..execution.trace import focus_locals, variable_history

Fact = tuple


# --------------------------------------------------------------- inference
@dataclass(frozen=True)
class Rule:
    name: str
    when: tuple[Fact, ...]
    then: tuple[Fact, ...]
    because: str


@dataclass
class Firing:
    rule: Rule
    bindings: dict
    derived: list[Fact]

    @property
    def text(self) -> str:
        return self.rule.because.format(**self.bindings)


def _unify(pattern: Fact, fact: Fact, bindings: dict) -> dict | None:
    if len(pattern) != len(fact):
        return None
    out = dict(bindings)
    for p, f in zip(pattern, fact):
        if isinstance(p, str) and p.startswith("?"):
            if p in out and out[p] != f:
                return None
            out[p] = f
        elif p != f:
            return None
    return out


def _substitute(pattern: Fact, bindings: dict) -> Fact:
    return tuple(bindings.get(p, p) if isinstance(p, str) else p for p in pattern)


def forward_chain(rules: list[Rule], facts: set[Fact]) -> list[Firing]:
    """Fire rules until the working memory stops growing. ``facts`` is extended in place."""
    firings: list[Firing] = []
    fired: set[tuple] = set()
    changed = True
    while changed:
        changed = False
        for rule in rules:
            matches = [{}]
            for premise in rule.when:
                matches = [b2 for b in matches for fact in facts
                           if (b2 := _unify(premise, fact, b)) is not None]
                if not matches:
                    break
            for binding in matches:
                key = (rule.name, tuple(sorted(binding.items(), key=lambda kv: kv[0])))
                if key in fired:
                    continue
                fired.add(key)
                derived = [_substitute(t, binding) for t in rule.then]
                new = [d for d in derived if d not in facts]
                facts.update(new)
                firings.append(Firing(rule, {k[1:]: v for k, v in binding.items()}, derived))
                changed = changed or bool(new)
    return firings


def R(name: str, when: list[Fact], then: list[Fact], because: str) -> Rule:
    return Rule(name, tuple(when), tuple(then), because)


RULES: list[Rule] = [
    # ---- ZeroDivisionError
    R("ZD1-loop-counter-starts-at-zero",
      [("error", "ZeroDivisionError"), ("divisor_is_loop_var", "?v", "?L"), ("range_from_zero", "?L")],
      [("strategy", "range_start_one", 90, "?L")],
      "`{v}` is the counter of the `for` loop on line {L}. `range` starts counting at 0, so the "
      "first time round the program divides by {v} = 0."),
    R("ZD2-length-of-empty-sequence",
      [("error", "ZeroDivisionError"), ("divisor_len", "?s"), ("empty", "?s")],
      [("strategy", "guard_empty", 85, "?s")],
      "The divisor is `len({s})`, and `{s}` is empty in this run, so its length is 0."),
    R("ZD3-divisor-is-zero",
      [("error", "ZeroDivisionError"), ("divisor", "?d")],
      [("strategy", "guard_divisor", 60, "?d")],
      "The divisor `{d}` has the value 0 at the moment of the division; division by zero is undefined."),
    # ---- IndexError
    R("IX1-range-goes-one-too-far",
      [("error", "IndexError"), ("range_len_plus", "?s", "?L")],
      [("strategy", "trim_range_stop", 90, "?L")],
      "The loop on line {L} counts up to len({s}) itself, but the last valid index of `{s}` is "
      "len({s}) - 1 (an off-by-one error)."),
    R("IX2-while-uses-less-or-equal",
      [("error", "IndexError"), ("while_lte_len", "?s", "?L")],
      [("strategy", "lte_to_lt", 90, "?L")],
      "The `while` on line {L} continues while the index is <= len({s}); the index len({s}) "
      "does not exist."),
    R("IX3-looks-one-element-ahead",
      [("error", "IndexError"), ("index_ahead", "?s", "?L")],
      [("strategy", "shrink_range", 85, "?L")],
      "The body reads the *next* element of `{s}`; on the last iteration there is no next element."),
    R("IX4-sequence-is-empty",
      [("error", "IndexError"), ("empty", "?s")],
      [("strategy", "guard_empty", 80, "?s")],
      "`{s}` is empty in this run, so it has no element at any index."),
    R("IX5-index-outside-range",
      [("error", "IndexError"), ("subscript", "?s", "?i")],
      [("strategy", "guard_index", 40, "?s", "?i")],
      "The index `{i}` is outside the valid range of `{s}`."),
    # ---- KeyError
    R("KE1-update-before-first-insert",
      [("error", "KeyError"), ("counting_update", "?d", "?L")],
      [("strategy", "dict_get_update", 90, "?d", "?L")],
      "Line {L} updates `{d}[key]` in place, which first has to *read* the old value - but the "
      "key is not in the dictionary the first time it is seen."),
    R("KE2-key-not-present",
      [("error", "KeyError"), ("key_missing", "?d", "?k")],
      [("strategy", "guard_key", 60, "?d", "?k")],
      "The key `{k}` was never stored in `{d}`."),
    # ---- NameError / UnboundLocalError
    R("NE1-misspelt-name",
      [("error", "NameError"), ("undefined", "?n"), ("close_match", "?n", "?c")],
      [("strategy", "rename", 90, "?n", "?c")],
      "`{n}` does not exist, but `{c}` does - this looks like a spelling mistake."),
    R("NE2-accumulator-without-start-value",
      [("error", "NameError"), ("augmented_uninit", "?n", "?L")],
      [("strategy", "init_variable", 85, "?n", "?L")],
      "Line {L} updates `{n}`, but `{n}` was never given a starting value."),
    R("NE3-text-without-quotes",
      [("error", "NameError"), ("bare_word", "?n")],
      [("strategy", "quote_word", 70, "?n")],
      "`{n}` is written without quotes, so Python looks for a variable called {n}."),
    R("UL1-global-assigned-inside-function",
      [("error", "UnboundLocalError"), ("unbound_local", "?n", "?f", "?L"), ("is_global", "?n")],
      [("strategy", "declare_global", 90, "?n", "?L")],
      "Assigning to `{n}` inside `{f}` makes it a new local variable, which hides the global "
      "`{n}` and has no value yet when it is read."),
    # ---- TypeError
    R("TE1-input-used-as-number",
      [("error", "TypeError"), ("input_var", "?v", "?L"), ("numeric_use", "?v")],
      [("strategy", "convert_input", 92, "?v", "?L")],
      "`{v}` comes from input() on line {L}. input() always returns text, and the program then "
      "uses `{v}` as a number."),
    R("TE2-text-joined-with-number",
      [("error", "TypeError"), ("concat_mismatch", "?t")],
      [("strategy", "wrap_str", 80)],
      "The `+` joins text with a value of type {t}. Text can only be joined with text."),
    R("TE3-for-over-a-number",
      [("error", "TypeError"), ("not_iterable", "int"), ("for_over_name", "?v", "?L")],
      [("strategy", "wrap_range", 90, "?L")],
      "A `for` loop needs a sequence, but `{v}` is a single integer. `range({v})` produces "
      "the numbers to loop over."),
    R("TE4-container-called-like-function",
      [("error", "TypeError"), ("called_container", "?v", "?t")],
      [("strategy", "call_to_index", 85, "?v")],
      "`{v}` is a {t}; round brackets try to *call* it. Items are read with square brackets."),
    R("TE5-function-returns-nothing",
      [("error", "TypeError"), ("none_from_function", "?f")],
      [("strategy", "add_return", 85, "?f")],
      "`{f}` computes a value but never returns it, so the caller receives None."),
    R("TE6-result-of-in-place-method",
      [("inplace_assign", "?v", "?m", "?L")],
      [("strategy", "drop_inplace_assign", 88, "?L")],
      "`.{m}()` changes the list in place and returns None; line {L} stores that None in `{v}`."),
    # ---- AttributeError
    R("AE1-method-from-another-language",
      [("error", "AttributeError"), ("attr_suggest", "?a", "?r", "?mode")],
      [("strategy", "replace_attr", 85, "?a", "?r", "?mode")],
      "This type has no `.{a}`; the Python equivalent is `{r}`."),
    # ---- ValueError
    R("VE1-decimal-text-to-int",
      [("error", "ValueError"), ("bad_int_literal", "?t"), ("float_text",)],
      [("strategy", "int_to_float", 85)],
      "int() cannot convert the text {t} because it contains a decimal point; float() can."),
    R("VE2-text-is-not-a-number",
      [("error", "ValueError"), ("bad_int_literal", "?t")],
      [("strategy", "try_except_value", 60)],
      "int() received the text {t}, which is not a whole number."),
    R("VE3-remove-missing-item",
      [("error", "ValueError"), ("remove_missing", "?s", "?x")],
      [("strategy", "guard_membership", 80, "?s", "?x")],
      "`{s}.remove({x})` fails when `{x}` is not in the list."),
    # ---- RecursionError
    R("RE1-same-argument-again",
      [("error", "RecursionError"), ("same_argument", "?f", "?L")],
      [("strategy", "shrink_argument", 90, "?f", "?L")],
      "On line {L} `{f}` calls itself with exactly the same argument, so it never gets closer "
      "to stopping."),
    R("RE2-no-base-case",
      [("error", "RecursionError"), ("no_base_case", "?f")],
      [("strategy", "add_base_case", 88, "?f")],
      "`{f}` calls itself on every path: there is no base case that returns without recursing."),
    R("RE3-moving-away-from-base-case",
      [("error", "RecursionError"), ("arg_trend", "?f", "increasing"), ("base_below", "?f")],
      [("strategy", "flip_recursive_step", 82, "?f")],
      "The argument of `{f}` grows with every call, while the base case waits for a small value."),
    R("RE4-base-case-can-be-skipped",
      [("error", "RecursionError"), ("base_eq", "?f", "?L")],
      [("strategy", "widen_base_case", 70, "?f", "?L")],
      "The base case on line {L} tests for one exact value with `==`; the argument jumped past "
      "it and kept going."),
    # ---- infinite loops
    R("IL1-loop-variable-never-changes",
      [("status", "step_limit"), ("stuck_var", "?v", "?L"), ("needs", "?v", "?dir")],
      [("strategy", "add_loop_update", 90, "?v", "?L", "?dir")],
      "The condition on line {L} tests `{v}`, but `{v}` never changes inside the loop, so the "
      "condition stays True forever."),
    R("IL2-loop-variable-moves-the-wrong-way",
      [("status", "step_limit"), ("wrong_direction", "?v", "?L")],
      [("strategy", "flip_loop_update", 85, "?v", "?L")],
      "`{v}` does change in the loop on line {L}, but in the direction that keeps the "
      "condition True."),
    R("IL3-list-grows-while-iterating",
      [("status", "step_limit"), ("mutating_iterated", "?s", "?L")],
      [("strategy", "iterate_copy", 85, "?s", "?L")],
      "The loop on line {L} iterates over `{s}` while the body adds items to `{s}`, so there is "
      "always one more item to visit."),
    # ---- syntax and logic
    R("SY1-syntax-error",
      [("syntax", "?kind", "?L")],
      [("strategy", "syntax_fix", 90, "?kind", "?L")],
      "Python cannot parse line {L} ({kind}), so nothing runs until it is corrected."),
    R("LG1-wrong-output",
      [("status", "ok"), ("output_mismatch",)],
      [("strategy", "mutation_search", 50)],
      "The program runs without errors but prints something different from the expected output, "
      "so the mistake is in the logic: an operator, a boundary or a starting value."),
]


# --------------------------------------------------------------- perception
ATTR_EQUIVALENTS = {  # methods learners bring from other languages
    ("list", "push"): ("append", "method"), ("list", "add"): ("append", "method"),
    ("list", "push_back"): ("append", "method"), ("list", "length"): ("len", "function"),
    ("list", "size"): ("len", "function"), ("str", "length"): ("len", "function"),
    ("str", "size"): ("len", "function"), ("dict", "size"): ("len", "function"),
    ("dict", "length"): ("len", "function"), ("str", "toUpperCase"): ("upper", "method"),
    ("str", "toLowerCase"): ("lower", "method"), ("str", "trim"): ("strip", "method"),
    ("str", "contains"): ("in", "operator"), ("list", "contains"): ("in", "operator"),
    ("set", "append"): ("add", "method"), ("set", "push"): ("add", "method"),
    ("dict", "has_key"): ("in", "operator"), ("list", "removeAt"): ("pop", "method"),
}
RUNTIME_TYPES = {"int": int, "float": float, "str": str, "list": list, "dict": dict,
                 "set": set, "tuple": tuple, "bool": bool}


def _int_value(node: ast.AST, values: dict) -> int | None:
    """Evaluate a simple index expression with the variable values at the failure."""
    try:
        if isinstance(node, ast.Constant) and isinstance(node.value, int):
            return node.value
        if isinstance(node, ast.Name):
            v = values.get(node.id)
            return int(v["r"]) if v and v["t"] == "int" else None
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            inner = _int_value(node.operand, values)
            return -inner if inner is not None else None
        if isinstance(node, ast.BinOp):
            left, right = _int_value(node.left, values), _int_value(node.right, values)
            if left is None or right is None:
                return None
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                return left * right
            if isinstance(node.op, ast.FloorDiv) and right:
                return left // right
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "len"
                and node.args and isinstance(node.args[0], ast.Name)):
            v = values.get(node.args[0].id)
            return v.get("len") if v else None
    except (ValueError, OverflowError):
        return None
    return None


def _range_loop(index: SourceIndex, node: ast.AST, var: str) -> ast.For | None:
    """The enclosing ``for var in range(...)`` loop, if any."""
    for anc in index.ancestors(node):
        if (isinstance(anc, ast.For) and isinstance(anc.target, ast.Name) and anc.target.id == var
                and isinstance(anc.iter, ast.Call) and isinstance(anc.iter.func, ast.Name)
                and anc.iter.func.id == "range"):
            return anc
    return None


def _len_of(node: ast.AST) -> str | None:
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "len"
            and node.args and isinstance(node.args[0], ast.Name)):
        return node.args[0].id
    return None


def _input_assignments(index: SourceIndex) -> dict[str, int]:
    """Names assigned directly from input(...) with no conversion -> line."""
    found = {}
    for node in ast.walk(index.tree):
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name) and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Name) and node.value.func.id == "input"):
            found[node.targets[0].id] = node.lineno
    return found


def _line_nodes(index: SourceIndex, line: int) -> list[ast.AST]:
    stmt = index.stmt_at.get(line)
    if stmt is None:
        return []
    if isinstance(stmt, (ast.If, ast.While)):
        return list(ast.walk(stmt.test))
    if isinstance(stmt, ast.For):
        return list(ast.walk(stmt.iter)) + list(ast.walk(stmt.target))
    if isinstance(stmt, (ast.FunctionDef, ast.ClassDef, ast.Try, ast.With)):
        return []
    return list(ast.walk(stmt))


class Perception:
    """Extracts facts (and human-readable evidence) from analysis + trace."""

    def __init__(self, source: str, analysis: dict, trace: dict | None, expected: str | None):
        self.source = source
        self.analysis = analysis
        self.trace = trace
        self.expected = expected
        self.facts: set[Fact] = set()
        self.evidence: list[str] = []
        self.index: SourceIndex | None = None

    def add(self, *fact) -> None:
        self.facts.add(tuple(fact))

    def run(self) -> tuple[set[Fact], list[str]]:
        if not self.analysis["ok"]:
            err = self.analysis["syntax_error"]
            self.add("status", "syntax_error")
            self.add("syntax", err["kind"], err["line"])
            self.evidence.append(f"Line {err['line']}: `{err.get('text', '').strip()}` - {err['message']}.")
            return self.facts, self.evidence
        self.index = SourceIndex(self.source)
        for issue in self.analysis["issues"]:
            self.add("issue", issue["code"], issue["line"])
        trace = self.trace
        if trace is None:
            return self.facts, self.evidence
        self.add("status", trace["status"])
        if trace["status"] == "ok":
            if self.expected is not None:
                from .workspace import normalise_output
                if normalise_output(trace["stdout"]) != normalise_output(self.expected):
                    self.add("output_mismatch")
                    self.evidence.append(f"Printed `{trace['stdout'].strip()[:120]}` but "
                                         f"`{self.expected.strip()[:120]}` was expected.")
            return self.facts, self.evidence
        if trace["status"] == "step_limit":
            self.loop_facts()
            return self.facts, self.evidence
        err = trace.get("error")
        if not err or trace["status"] != "error":
            return self.facts, self.evidence
        self.add("error", err["type"])
        line = err.get("line")
        steps = trace["steps"]
        values = focus_locals(steps[-1]) if steps else {}
        if line:
            self.add("error_line", line)
            self.evidence.append(f"Execution stopped at step {len(steps)} on line {line}: "
                                 f"`{self.index.line_text(line).strip()}`.")
        handler = getattr(self, "see_" + err["type"], None)
        if handler and line:
            handler(err, line, values)
        return self.facts, self.evidence

    def value_note(self, name: str, values: dict) -> None:
        if name in values:
            history = variable_history(self.trace, name)
            origin = f" (last set on line {history[-1]['line']}, step {history[-1]['step'] + 1})" if history else ""
            self.evidence.append(f"At that moment `{name}` = {values[name]['r']}{origin}.")

    # ----------------------------------------------------------- arithmetic
    def see_ZeroDivisionError(self, err: dict, line: int, values: dict) -> None:
        divisions = [n for n in _line_nodes(self.index, line)
                     if isinstance(n, (ast.BinOp, ast.AugAssign))
                     and isinstance(n.op, (ast.Div, ast.FloorDiv, ast.Mod))]
        chosen = None
        for node in divisions:
            divisor = node.right if isinstance(node, ast.BinOp) else node.value
            if _int_value(divisor, values) == 0 or (
                    isinstance(divisor, ast.Name) and values.get(divisor.id, {}).get("r") in ("0", "0.0")):
                chosen = divisor
                break
        if chosen is None and divisions:
            node = divisions[0]
            chosen = node.right if isinstance(node, ast.BinOp) else node.value
        if chosen is None:
            return
        self.add("divisor", self.index.segment(chosen))
        if isinstance(chosen, ast.Name):
            self.value_note(chosen.id, values)
            loop = _range_loop(self.index, chosen, chosen.id)
            if loop is not None:
                self.add("divisor_is_loop_var", chosen.id, loop.lineno)
                args = loop.iter.args
                if len(args) == 1 or (isinstance(args[0], ast.Constant) and args[0].value == 0):
                    self.add("range_from_zero", loop.lineno)
        seq = _len_of(chosen)
        if seq:
            self.add("divisor_len", seq)
            if values.get(seq, {}).get("len") == 0:
                self.add("empty", seq)
                self.evidence.append(f"`{seq}` is empty at that moment, so len({seq}) is 0.")

    # ------------------------------------------------------------- indexing
    def see_IndexError(self, err: dict, line: int, values: dict) -> None:
        nodes = _line_nodes(self.index, line)
        if "pop from empty" in err["message"]:
            for n in nodes:
                if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                        and n.func.attr == "pop" and isinstance(n.func.value, ast.Name)):
                    self.add("empty", n.func.value.id)
                    self.evidence.append(f"`{n.func.value.id}` is empty, so there is nothing to pop.")
            return
        subs = [n for n in nodes if isinstance(n, ast.Subscript) and isinstance(n.value, ast.Name)
                and not isinstance(n.slice, ast.Slice)]
        chosen = None
        for sub in subs:
            size = values.get(sub.value.id, {}).get("len")
            idx = _int_value(sub.slice, values)
            if size is not None and idx is not None and not (-size <= idx < size):
                chosen = sub
                self.evidence.append(
                    f"`{self.index.segment(sub)}` asks for index {idx}, but `{sub.value.id}` has "
                    f"{size} item(s), so the valid indexes are "
                    + (f"0 … {size - 1}." if size else "none - it is empty."))
                if size == 0:
                    self.add("empty", sub.value.id)
                break
        if chosen is None and subs:
            chosen = subs[0]
        if chosen is None:
            return
        seq, idx = chosen.value.id, chosen.slice
        self.add("subscript", seq, self.index.segment(idx))
        base = idx.left if isinstance(idx, ast.BinOp) and isinstance(idx.op, ast.Add) else idx
        if isinstance(base, ast.Name):
            loop = _range_loop(self.index, chosen, base.id)
            if loop is not None:
                args = loop.iter.args
                stop = args[0] if len(args) == 1 else args[1]
                if isinstance(stop, ast.BinOp) and isinstance(stop.op, ast.Add) and (
                        _len_of(stop.left) == seq or _len_of(stop.right) == seq):
                    self.add("range_len_plus", seq, loop.lineno)
                elif _len_of(stop) == seq and idx is not base:
                    self.add("index_ahead", seq, loop.lineno)
            for anc in self.index.ancestors(chosen):
                if (isinstance(anc, ast.While) and isinstance(anc.test, ast.Compare)
                        and len(anc.test.ops) == 1 and isinstance(anc.test.left, ast.Name)
                        and anc.test.left.id == base.id
                        and _len_of(anc.test.comparators[0]) == seq):
                    if isinstance(anc.test.ops[0], ast.LtE) and idx is base:
                        self.add("while_lte_len", seq, anc.lineno)
                    elif isinstance(anc.test.ops[0], ast.Lt) and idx is not base:
                        self.add("index_ahead", seq, anc.lineno)
                    break

    def see_KeyError(self, err: dict, line: int, values: dict) -> None:
        stmt = self.index.stmt_at.get(line)
        for n in _line_nodes(self.index, line):
            if (isinstance(n, ast.Subscript) and isinstance(n.value, ast.Name)
                    and values.get(n.value.id, {}).get("t", "").lower().endswith("dict")):
                name = n.value.id
                self.add("key_missing", name, self.index.segment(n.slice))
                keys = [k["r"] for k, _ in values[name].get("entries", [])][:8]
                self.evidence.append(f"The key {err['message']} is not in `{name}`; its keys are "
                                     f"{{{', '.join(keys)}}}.")
                if isinstance(stmt, ast.AugAssign) and stmt.target is n:
                    self.add("counting_update", name, line)
                elif (isinstance(stmt, ast.Assign) and any(
                        isinstance(x, ast.Subscript) and isinstance(x.value, ast.Name)
                        and x.value.id == name and ast.dump(x.slice) == ast.dump(n.slice)
                        for x in ast.walk(stmt.value))
                        and any(isinstance(t, ast.Subscript) for t in stmt.targets)):
                    self.add("counting_update", name, line)
                return

    # ---------------------------------------------------------------- names
    def _known_names(self, line: int) -> set[str]:
        names = set(bound_in_scope(self.index.tree))
        stmt = self.index.stmt_at.get(line)
        fn = self.index.enclosing_function(stmt) if stmt is not None else None
        if fn is not None:
            names |= bound_in_scope(fn) | {a.arg for a in fn.args.args}
        return names

    def see_NameError(self, err: dict, line: int, values: dict) -> None:
        match = re.search(r"name '(\w+)' is not defined", err["message"])
        if not match:
            return
        name = match.group(1)
        self.add("undefined", name)
        stmt = self.index.stmt_at.get(line)
        if isinstance(stmt, ast.AugAssign) and isinstance(stmt.target, ast.Name) and stmt.target.id == name:
            self.add("augmented_uninit", name, line)
        known = (self._known_names(line) | set(dir(builtins))) - {name}
        augmented = {n.target for n in ast.walk(self.index.tree) if isinstance(n, ast.AugAssign)}
        plain = {n.id for n in ast.walk(self.index.tree)  # names that receive a real first value
                 if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store) and n not in augmented}
        candidates = sorted((known & (plain | set(dir(builtins)) | set(self.index.functions())))
                            | {a.arg for n in ast.walk(self.index.tree)
                               if isinstance(n, ast.arguments) for a in n.args})
        close = difflib.get_close_matches(name, candidates, n=1, cutoff=0.72)
        if close:
            self.add("close_match", name, close[0])
            self.evidence.append(f"There is no `{name}`, but there is a `{close[0]}`.")
        for n in _line_nodes(self.index, line):
            if (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "print"
                    and any(isinstance(a, ast.Name) and a.id == name for a in n.args) and not close):
                self.add("bare_word", name)

    def see_UnboundLocalError(self, err: dict, line: int, values: dict) -> None:
        match = re.search(r"variable '(\w+)'", err["message"])
        stmt = self.index.stmt_at.get(line)
        fn = self.index.enclosing_function(stmt) if stmt is not None else None
        if not match or fn is None:
            return
        name = match.group(1)
        self.add("unbound_local", name, fn.name, fn.lineno)
        if name in bound_in_scope(self.index.tree):
            self.add("is_global", name)
            self.evidence.append(f"`{name}` exists at module level, but `{fn.name}` assigns to it, "
                                 f"which creates a separate local `{name}`.")

    # ---------------------------------------------------------------- types
    def see_TypeError(self, err: dict, line: int, values: dict) -> None:
        msg = err["message"]
        nodes = _line_nodes(self.index, line)
        inputs = _input_assignments(self.index)
        names_here = [n.id for n in nodes if isinstance(n, ast.Name)]
        text_inputs = [n for n in names_here if n in inputs and values.get(n, {}).get("t") == "str"]
        numeric_context = bool(re.search(
            r"unsupported operand|not supported between|cannot be interpreted as an integer|"
            r"can only concatenate|must be str, not", msg))
        for name in dict.fromkeys(text_inputs):
            self.add("input_var", name, inputs[name])
            if numeric_context and self._used_numerically(name, nodes, values):
                self.add("numeric_use", name)
                self.evidence.append(f"`{name}` = {values[name]['r']} is text (type str), not a number.")
        m = re.search(r'can only concatenate str \(not "(\w+)"\) to str', msg) or \
            re.search(r"unsupported operand type\(s\) for \+: '(\w+)' and 'str'", msg)
        if m and m.group(1) != "NoneType":
            self.add("concat_mismatch", m.group(1))
        m = re.search(r"'(\w+)' object is not iterable", msg)
        if m:
            self.add("not_iterable", m.group(1))
            stmt = self.index.stmt_at.get(line)
            if isinstance(stmt, ast.For) and isinstance(stmt.iter, ast.Name):
                self.add("for_over_name", stmt.iter.id, line)
                self.value_note(stmt.iter.id, values)
        m = re.search(r"'(\w+)' object is not callable", msg)
        if m:
            for n in nodes:
                if (isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                        and values.get(n.func.id, {}).get("t") in ("list", "dict", "tuple", "str")
                        and len(n.args) == 1):
                    self.add("called_container", n.func.id, values[n.func.id]["t"])
        if "NoneType" in msg:
            self.none_origin(line, values, nodes)

    def _used_numerically(self, name: str, nodes: list[ast.AST], values: dict) -> bool:
        def is_number(node: ast.AST) -> bool:
            if isinstance(node, ast.Constant):
                return isinstance(node.value, (int, float)) and not isinstance(node.value, bool)
            if isinstance(node, ast.Name):
                return values.get(node.id, {}).get("t") in ("int", "float")
            return isinstance(node, ast.BinOp) or (
                isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id in ("len", "int", "float", "sum", "abs", "round"))

        for n in nodes:
            if isinstance(n, ast.BinOp):
                for side, other in ((n.left, n.right), (n.right, n.left)):
                    if isinstance(side, ast.Name) and side.id == name and is_number(other):
                        return True
            elif isinstance(n, ast.Compare):
                parts = [n.left] + n.comparators
                if any(isinstance(p, ast.Name) and p.id == name for p in parts) and \
                        any(is_number(p) for p in parts):
                    return True
            elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "range":
                if any(isinstance(a, ast.Name) and a.id == name for a in n.args):
                    return True
            elif isinstance(n, ast.AugAssign):
                if isinstance(n.value, ast.Name) and n.value.id == name and \
                        isinstance(n.target, ast.Name) and is_number(n.target):
                    return True
        return False

    def none_origin(self, line: int, values: dict, nodes: list[ast.AST]) -> None:
        """Why is a value None?  In-place method result, or a function without return."""
        none_names = [n.id for n in nodes if isinstance(n, ast.Name)
                      and values.get(n.id, {}).get("t") == "NoneType"]
        functions = self.index.functions()
        for node in ast.walk(self.index.tree):
            if not (isinstance(node, ast.Assign) and len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name) and isinstance(node.value, ast.Call)):
                continue
            target, call = node.targets[0].id, node.value
            if target not in none_names:
                continue
            if isinstance(call.func, ast.Attribute) and call.func.attr in (
                    "sort", "append", "reverse", "extend", "insert", "remove", "clear", "update", "add"):
                self.add("inplace_assign", target, call.func.attr, node.lineno)
                self.evidence.append(f"`{target}` is None because line {node.lineno} stores the "
                                     f"result of `.{call.func.attr}()`, which returns None.")
            elif isinstance(call.func, ast.Name) and call.func.id in functions:
                fn = functions[call.func.id]
                if not any(isinstance(n, ast.Return) and n.value is not None for n in ast.walk(fn)):
                    self.add("none_from_function", fn.name)
                    self.evidence.append(f"`{target}` is None because `{fn.name}` has no "
                                         f"`return` statement with a value.")
        for n in nodes:  # print(f(x) + 1) with f returning nothing
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in functions:
                fn = functions[n.func.id]
                if not any(isinstance(x, ast.Return) and x.value is not None for x in ast.walk(fn)):
                    self.add("none_from_function", fn.name)

    def see_AttributeError(self, err: dict, line: int, values: dict) -> None:
        match = re.search(r"'(\w+)' object has no attribute '(\w+)'", err["message"])
        if not match:
            return
        tname, attr = match.groups()
        if tname == "NoneType":
            self.none_origin(line, values, _line_nodes(self.index, line))
            return
        if (tname, attr) in ATTR_EQUIVALENTS:
            repl, mode = ATTR_EQUIVALENTS[(tname, attr)]
            self.add("attr_suggest", attr, repl, mode)
            return
        runtime = RUNTIME_TYPES.get(tname)
        if runtime is not None:
            close = difflib.get_close_matches(attr, [a for a in dir(runtime) if not a.startswith("_")],
                                              n=1, cutoff=0.7)
            if close:
                self.add("attr_suggest", attr, close[0], "method")
                self.evidence.append(f"A {tname} has no `.{attr}`, but it does have `.{close[0]}`.")

    def see_ValueError(self, err: dict, line: int, values: dict) -> None:
        msg = err["message"]
        match = re.search(r"invalid literal for int\(\) with base 10: (.+)$", msg)
        if match:
            text = match.group(1)
            self.add("bad_int_literal", text)
            if re.fullmatch(r"['\"]\s*-?\d*\.\d+\s*['\"]", text):
                self.add("float_text")
        if "not in list" in msg:
            for n in _line_nodes(self.index, line):
                if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                        and n.func.attr == "remove" and isinstance(n.func.value, ast.Name) and n.args):
                    self.add("remove_missing", n.func.value.id, self.index.segment(n.args[0]))

    # ------------------------------------------------------------ recursion
    def see_RecursionError(self, err: dict, line: int, values: dict) -> None:
        steps = self.trace["steps"]
        name = next((s["func"] for s in reversed(steps) if s["func"] != "<module>"), None)
        fn = self.index.functions().get(name) if name else None
        if fn is None:
            return
        self.add("recursive_fn", fn.name)
        for issue in self.analysis["issues"]:
            if issue["code"] == "no-base-case" and issue["line"] == fn.lineno:
                self.add("no_base_case", fn.name)
            if issue["code"] == "recursion-no-progress" and fn.lineno <= issue["line"] <= fn.end_lineno:
                self.add("same_argument", fn.name, issue["line"])
        params = [a.arg for a in fn.args.args]
        if params:
            seen = [ch["after"] for s in steps for ch in s["changes"]
                    if ch["kind"] == "param" and ch["func"] == fn.name and ch["name"] == params[0]][:8]
            numbers = []
            for value in seen:
                try:
                    numbers.append(float(value))
                except ValueError:
                    break
            if len(numbers) >= 3:
                trend = ("increasing" if all(b > a for a, b in zip(numbers, numbers[1:])) else
                         "decreasing" if all(b < a for a, b in zip(numbers, numbers[1:])) else "constant")
                self.add("arg_trend", fn.name, trend)
                self.evidence.append(f"Successive calls received {params[0]} = "
                                     f"{', '.join(seen[:6])}, … ({trend}).")
            for node in ast.walk(fn):
                if (isinstance(node, ast.If) and isinstance(node.test, ast.Compare)
                        and len(node.test.ops) == 1 and isinstance(node.test.left, ast.Name)
                        and node.test.left.id == params[0]
                        and isinstance(node.test.comparators[0], ast.Constant)):
                    if isinstance(node.test.ops[0], ast.Eq):
                        self.add("base_eq", fn.name, node.lineno)
                    if isinstance(node.test.ops[0], (ast.Eq, ast.LtE, ast.Lt)):
                        self.add("base_below", fn.name)

    # ------------------------------------------------------- infinite loops
    def loop_facts(self) -> None:
        counts = self.trace["stats"]["line_counts"]
        loops = [n for n in ast.walk(self.index.tree) if isinstance(n, (ast.While, ast.For))]
        loops = [lp for lp in loops if counts.get(lp.lineno, 0) > 3]
        if not loops:
            return
        hot = max(loops, key=lambda lp: (counts.get(lp.lineno, 0), lp.lineno))
        runs = counts[hot.lineno]
        self.add("hot_loop", hot.lineno)
        self.evidence.append(f"The loop header on line {hot.lineno} "
                             f"(`{self.index.line_text(hot.lineno).strip()}`) was evaluated {runs} "
                             f"times before the run was stopped.")
        if isinstance(hot, ast.For):
            if isinstance(hot.iter, ast.Name):
                for issue in self.analysis["issues"]:
                    if issue["code"] == "mutate-while-iterating":
                        self.add("mutating_iterated", hot.iter.id, hot.lineno)
            return
        test = hot.test
        if isinstance(test, ast.Constant) and test.value:
            self.add("while_true", hot.lineno)
            return
        first_entry = next((s["i"] for s in self.trace["steps"] if s["line"] == hot.lineno), 0)
        for name in dict.fromkeys(n.id for n in ast.walk(test) if isinstance(n, ast.Name)):
            wants = self._needed_direction(test, name)
            history = [h for h in variable_history(self.trace, name) if h["step"] > first_entry]
            if not history:
                if wants:
                    self.add("stuck_var", name, hot.lineno)
                    self.add("needs", name, wants)
                    final = focus_locals(self.trace["steps"][-1]).get(name, {}).get("r", "?")
                    self.evidence.append(f"`{name}` stayed at {final} for the whole loop - nothing "
                                         f"in the body changes it.")
                continue
            try:
                values = [float(h["value"]) for h in history[:12]]
            except ValueError:
                continue
            rising = all(b > a for a, b in zip(values, values[1:]))
            falling = all(b < a for a, b in zip(values, values[1:]))
            if wants and ((wants == "increase" and falling) or (wants == "decrease" and rising)):
                self.add("wrong_direction", name, hot.lineno)
                shown = ", ".join(h["value"] for h in history[:6])
                self.evidence.append(f"`{name}` went {shown}, … - moving away from the value "
                                     f"that would end the loop.")

    @staticmethod
    def _needed_direction(test: ast.AST, name: str) -> str | None:
        """Which way must ``name`` move for the condition to become False?"""
        if isinstance(test, ast.BoolOp):
            for value in test.values:
                found = Perception._needed_direction(value, name)
                if found:
                    return found
            return None
        if not (isinstance(test, ast.Compare) and len(test.ops) == 1):
            return None
        left, op, right = test.left, test.ops[0], test.comparators[0]
        if isinstance(left, ast.Name) and left.id == name:
            if isinstance(op, (ast.Lt, ast.LtE, ast.NotEq)):
                return "increase"
            if isinstance(op, (ast.Gt, ast.GtE)):
                return "decrease"
        if isinstance(right, ast.Name) and right.id == name:
            if isinstance(op, (ast.Lt, ast.LtE)):
                return "decrease"
            if isinstance(op, (ast.Gt, ast.GtE, ast.NotEq)):
                return "increase"
        return None


def diagnose(source: str, analysis: dict, trace: dict | None,
             expected: str | None = None) -> dict:
    """Run perception + forward chaining. Returns facts, firings and ranked strategies."""
    facts, evidence = Perception(source, analysis, trace, expected).run()
    firings = forward_chain(RULES, facts)
    strategies = sorted({f for f in facts if f and f[0] == "strategy"}, key=lambda f: -f[2])
    return {"facts": facts, "evidence": evidence, "firings": firings,
            "strategies": [{"name": s[1], "priority": s[2], "args": list(s[3:])} for s in strategies]}
