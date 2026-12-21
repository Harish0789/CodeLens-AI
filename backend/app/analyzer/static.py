"""Source Code Analyzer - everything that can be learned *before* execution.

Pipeline:  source text -> tokens (lexing) -> AST (parsing) -> structure,
metrics, issues, complexity estimate, quality score and a flowchart.
"""
from __future__ import annotations

import ast
import io
import keyword
import re
import token as token_mod
import tokenize

from ..execution.errors import knowledge_for
from .complexity import estimate
from .optimize import algorithm_note
from .optimize import suggest as suggest_speedups
from .flow import build_flowchart
from .issues import find_issues
from .source import LOOP_NODES, SourceIndex

MAX_AST_NODES = 700

SYNTAX_HINTS: list[tuple[str, str, str]] = [
    (r"expected ':'", "missing-colon",
     "This line starts a block (if / for / while / def / class / else), so it must end with a colon `:`."),
    (r"was never closed", "unclosed-bracket",
     "A bracket was opened but never closed. Every `(`, `[` and `{` needs its partner."),
    (r"unmatched '(.)'|closing parenthesis .* does not match", "unmatched-bracket",
     "There is a closing bracket with no matching opening bracket."),
    (r"unterminated string|EOL while scanning", "unterminated-string",
     "A piece of text is missing its closing quote."),
    (r"Maybe you meant '==' or ':=' instead of '='", "assign-in-condition",
     "A single `=` assigns a value. To compare two values inside a condition, use `==`."),
    (r"Missing parentheses in call to 'print'", "print-statement",
     "In Python 3 `print` is a function: write `print(...)` with parentheses."),
    (r"expected an indented block", "missing-indent",
     "The line after a block header must be indented (4 spaces)."),
    (r"unexpected indent", "unexpected-indent",
     "This line is indented more than the line above it, but no block was started."),
    (r"unindent does not match", "bad-dedent",
     "This line's indentation does not line up with any enclosing block."),
    (r"invalid syntax. Perhaps you forgot a comma", "missing-comma",
     "Two values are next to each other with nothing between them - a comma or an operator is missing."),
    (r"cannot assign to", "bad-assignment-target",
     "The left side of `=` must be a variable name (or an item / attribute), not a value or expression."),
    (r"invalid decimal literal|invalid character", "bad-token",
     "Python found a character or number it does not understand here."),
    (r"'return' outside function", "return-outside-function",
     "`return` only makes sense inside a function body."),
    (r"'break' outside loop|'continue' not properly in loop", "loop-keyword-outside-loop",
     "`break` and `continue` can only be used inside a loop."),
    (r"inconsistent use of tabs", "tabs-and-spaces",
     "Tabs and spaces are mixed in the indentation. Use 4 spaces everywhere."),
]


def describe_syntax_error(exc: SyntaxError, source: str) -> dict:
    message = exc.msg or "invalid syntax"
    kind, hint = "invalid-syntax", ("Python could not understand this line. Check brackets, quotes, "
                                    "colons and operators around the marked position.")
    for pattern, code, text in SYNTAX_HINTS:
        if re.search(pattern, message):
            kind, hint = code, text
            break
    lines = source.splitlines()
    line = exc.lineno or 1
    info = knowledge_for("IndentationError" if isinstance(exc, IndentationError) else "SyntaxError")
    return {
        "type": type(exc).__name__, "message": message, "line": line, "offset": exc.offset,
        "end_line": getattr(exc, "end_lineno", None), "kind": kind, "hint": hint,
        "text": lines[line - 1] if 0 < line <= len(lines) else (exc.text or "").rstrip("\n"),
        "category": "syntax", "friendly": info["meaning"], "concept": info["concept"],
        "traceback": [],
    }


# -------------------------------------------------------------------- lexing
def tokenize_source(source: str) -> dict:
    counts = {"keyword": 0, "identifier": 0, "number": 0, "string": 0, "operator": 0, "comment": 0}
    sample = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            kind = None
            if tok.type == token_mod.NAME:
                kind = "keyword" if keyword.iskeyword(tok.string) else "identifier"
            elif tok.type == token_mod.NUMBER:
                kind = "number"
            elif tok.type in (token_mod.STRING, getattr(token_mod, "FSTRING_START", -1)):
                kind = "string"
            elif tok.type == token_mod.OP:
                kind = "operator"
            elif tok.type == token_mod.COMMENT:
                kind = "comment"
            if kind:
                counts[kind] += 1
                if len(sample) < 240:
                    sample.append({"kind": kind, "text": tok.string[:40], "line": tok.start[0]})
    except (tokenize.TokenError, IndentationError, SyntaxError):
        pass  # the parser reports the real problem; partial token counts are still useful
    return {"counts": counts, "total": sum(counts.values()), "sample": sample}


# ------------------------------------------------------------------- AST view
def _expr_label(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return f"Name: {node.id}"
    if isinstance(node, ast.Constant):
        return f"Constant: {node.value!r}"[:60]
    if isinstance(node, ast.BinOp):
        return f"BinOp: {type(node.op).__name__}"
    if isinstance(node, ast.BoolOp):
        return f"BoolOp: {type(node.op).__name__}"
    if isinstance(node, ast.UnaryOp):
        return f"UnaryOp: {type(node.op).__name__}"
    if isinstance(node, ast.Compare):
        return "Compare: " + ", ".join(type(op).__name__ for op in node.ops)
    if isinstance(node, ast.Call):
        return "Call"
    if isinstance(node, ast.Attribute):
        return f"Attribute: .{node.attr}"
    if isinstance(node, ast.arg):
        return f"arg: {node.arg}"
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return f"{type(node).__name__}: {node.name}"
    if isinstance(node, ast.alias):
        return f"alias: {node.name}"
    if isinstance(node, ast.keyword):
        return f"keyword: {node.arg}"
    return type(node).__name__


def ast_view(tree: ast.AST) -> dict:
    """The AST as a small JSON tree: {label, line, children}."""
    budget = [MAX_AST_NODES]

    def build(node: ast.AST) -> dict:
        budget[0] -= 1
        item = {"label": _expr_label(node)}
        if hasattr(node, "lineno"):
            item["line"] = node.lineno
        children = []
        for field, value in ast.iter_fields(node):
            if field in ("ctx", "type_comment", "type_ignores", "kind", "type_params"):
                continue
            nodes = value if isinstance(value, list) else [value]
            nodes = [n for n in nodes if isinstance(n, ast.AST)
                     and not isinstance(n, (ast.operator, ast.cmpop, ast.boolop, ast.unaryop,
                                            ast.expr_context))]
            for child in nodes:
                if budget[0] <= 0:
                    break
                built = build(child)
                built["field"] = field
                children.append(built)
        if children:
            item["children"] = children
        return item

    root = build(tree)
    root["truncated"] = budget[0] <= 0
    return root


# -------------------------------------------------------------------- metrics
def _nesting(node: ast.AST, depth: int = 0) -> int:
    best = depth
    for child in ast.iter_child_nodes(node):
        deeper = depth + 1 if isinstance(child, (ast.If, ast.For, ast.While, ast.Try, ast.With)) else depth
        best = max(best, _nesting(child, deeper))
    return best


def _cyclomatic(node: ast.AST) -> int:
    score = 1
    for n in ast.walk(node):
        if isinstance(n, (ast.If, ast.For, ast.While, ast.ExceptHandler, ast.IfExp, ast.Assert,
                          ast.AsyncFor)):
            score += 1
        elif isinstance(n, ast.BoolOp):
            score += len(n.values) - 1
        elif isinstance(n, ast.comprehension):
            score += 1 + len(n.ifs)
    return score


def structure_of(index: SourceIndex) -> dict:
    tree = index.tree
    functions, classes, loops, imports = [], [], [], []
    branches = 0
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            recursive = any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                            and n.func.id == node.name for n in ast.walk(node))
            functions.append({"name": node.name, "line": node.lineno,
                              "end_line": getattr(node, "end_lineno", node.lineno),
                              "params": [a.arg for a in node.args.args],
                              "recursive": recursive, "cyclomatic": _cyclomatic(node)})
        elif isinstance(node, ast.ClassDef):
            classes.append({"name": node.name, "line": node.lineno,
                            "methods": [n.name for n in node.body if isinstance(n, ast.FunctionDef)]})
        elif isinstance(node, LOOP_NODES):
            depth = 1 + sum(1 for a in index.ancestors(node) if isinstance(a, LOOP_NODES))
            loops.append({"kind": "while" if isinstance(node, ast.While) else "for",
                          "line": node.lineno, "depth": depth,
                          "header": index.line_text(node.lineno).strip().rstrip(":")})
        elif isinstance(node, ast.If):
            branches += 1
        elif isinstance(node, ast.Import):
            imports.extend(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            imports.append(node.module or ".")
    functions.sort(key=lambda f: f["line"])
    loops.sort(key=lambda lp: lp["line"])
    return {"functions": functions, "classes": classes, "loops": loops,
            "branches": branches, "imports": sorted(set(imports))}


def metrics_of(source: str, index: SourceIndex | None, structure: dict | None) -> dict:
    lines = source.splitlines()
    blank = sum(1 for ln in lines if not ln.strip())
    comment = sum(1 for ln in lines if ln.strip().startswith("#"))
    data = {"lines": len(lines), "code_lines": len(lines) - blank - comment,
            "comment_lines": comment, "blank_lines": blank}
    if index is not None and structure is not None:
        data.update(
            functions=len(structure["functions"]), classes=len(structure["classes"]),
            loops=len(structure["loops"]), branches=structure["branches"],
            max_nesting=_nesting(index.tree), cyclomatic=_cyclomatic(index.tree),
            max_loop_depth=max((lp["depth"] for lp in structure["loops"]), default=0))
    return data


def quality_of(issues: list[dict], metrics: dict, structure: dict) -> dict:
    score = 100
    notes = []
    errors = sum(1 for i in issues if i["severity"] == "error")
    warnings = sum(1 for i in issues if i["severity"] == "warning")
    infos = sum(1 for i in issues if i["severity"] == "info")
    score -= errors * 18 + warnings * 8 + infos * 2
    if errors:
        notes.append(f"{errors} problem(s) that will stop the program")
    if warnings:
        notes.append(f"{warnings} likely bug(s) or risky pattern(s)")
    if metrics.get("max_nesting", 0) > 3:
        score -= 5 * (metrics["max_nesting"] - 3)
        notes.append(f"deep nesting ({metrics['max_nesting']} levels) makes the logic hard to follow")
    if metrics.get("cyclomatic", 0) > 10:
        score -= min(15, metrics["cyclomatic"] - 10)
        notes.append(f"many decision points (cyclomatic complexity {metrics['cyclomatic']})")
    long_functions = [f["name"] for f in structure["functions"] if f["end_line"] - f["line"] > 40]
    if long_functions:
        score -= 5
        notes.append("long function(s): " + ", ".join(long_functions))
    if metrics["code_lines"] > 20 and metrics["comment_lines"] == 0:
        score -= 4
        notes.append("no comments in a program of this size")
    if errors:      # a program that will crash cannot rate above "Fair"
        score = min(score, 60)
    elif warnings:  # a likely bug caps the rating at "Good"
        score = min(score, 84)
    score = max(0, min(100, score))
    label = "Excellent" if score >= 90 else "Good" if score >= 75 else "Fair" if score >= 55 else "Needs work"
    if notes:
        summary = "Points to look at: " + "; ".join(notes) + "."
    else:
        summary = ("The code is structurally simple, with no risky patterns detected and a "
                   "manageable number of decision points.")
    return {"score": score, "label": label, "summary": summary,
            "counts": {"error": errors, "warning": warnings, "info": infos}}


# ----------------------------------------------------------------------- main
def analyze(source: str) -> dict:
    """Full static analysis of a Python program."""
    tokens = tokenize_source(source)
    try:
        index = SourceIndex(source)
    except SyntaxError as exc:
        err = describe_syntax_error(exc, source)
        issue = {"severity": "error", "code": err["kind"], "line": err["line"],
                 "message": f"{err['type']}: {err['message']}", "hint": err["hint"]}
        return {"ok": False, "language": "python", "syntax_error": err, "tokens": tokens,
                "metrics": metrics_of(source, None, None), "structure": None, "issues": [issue],
                "complexity": None, "ast": None, "flow": None,
                "quality": {"score": 0, "label": "Does not run",
                            "summary": "The program has a syntax error, so Python cannot run any of it yet.",
                            "counts": {"error": 1, "warning": 0, "info": 0}}}
    except (ValueError, RecursionError, MemoryError) as exc:
        err = {"type": type(exc).__name__, "message": str(exc), "line": 1, "kind": "unparseable",
               "hint": "The source could not be parsed.", "category": "syntax", "traceback": [],
               "friendly": "The source could not be parsed.", "concept": "", "text": "", "offset": None}
        return {"ok": False, "language": "python", "syntax_error": err, "tokens": tokens,
                "metrics": metrics_of(source, None, None), "structure": None,
                "issues": [{"severity": "error", "code": "unparseable", "line": 1,
                            "message": str(exc), "hint": ""}],
                "complexity": None, "ast": None, "flow": None,
                "quality": {"score": 0, "label": "Does not run", "summary": str(exc),
                            "counts": {"error": 1, "warning": 0, "info": 0}}}

    structure = structure_of(index)
    metrics = metrics_of(source, index, structure)
    issues = find_issues(index)
    from ..agents import concepts  # the algorithm cards live with the tutor; imported late to avoid a cycle
    card = concepts.detect(index)
    return {
        "ok": True, "language": "python", "syntax_error": None, "tokens": tokens,
        "metrics": metrics, "structure": structure, "issues": issues,
        "complexity": estimate(index), "quality": quality_of(issues, metrics, structure),
        # where time is lost and what to change; `auto` marks changes the agent can apply and verify
        "optimizations": [f.public() for f in suggest_speedups(source)],
        "algorithm": card and {"key": card.key, "name": card.name, "efficiency": algorithm_note(card.key)},
        "ast": ast_view(index.tree), "flow": build_flowchart(index),
    }
