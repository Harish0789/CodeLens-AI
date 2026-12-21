"""Shared view of a parsed Python program: lines, AST and line -> statement map."""
from __future__ import annotations

import ast

LOOP_NODES = (ast.For, ast.While, ast.AsyncFor)
BLOCK_NODES = (ast.If, ast.For, ast.While, ast.AsyncFor, ast.FunctionDef,
               ast.AsyncFunctionDef, ast.ClassDef, ast.With, ast.Try)


class SourceIndex:
    """Parsed source with fast lookups used by the tracer, analyzer and agents."""

    def __init__(self, source: str):
        self.source = source
        self.lines = source.splitlines()
        self.tree = ast.parse(source)
        self.stmt_at: dict[int, ast.stmt] = {}
        self.parent: dict[ast.AST, ast.AST] = {}
        for node in ast.walk(self.tree):
            for child in ast.iter_child_nodes(node):
                self.parent[child] = node
            if isinstance(node, ast.stmt):
                self.stmt_at.setdefault(node.lineno, node)  # walk is breadth-first: outermost wins

    def line_text(self, line: int | None) -> str:
        if line and 0 < line <= len(self.lines):
            return self.lines[line - 1]
        return ""

    def segment(self, node: ast.AST) -> str:
        return ast.get_source_segment(self.source, node) or ""

    def ancestors(self, node: ast.AST):
        while node in self.parent:
            node = self.parent[node]
            yield node

    def enclosing_loop(self, node: ast.AST) -> ast.AST | None:
        for anc in self.ancestors(node):
            if isinstance(anc, LOOP_NODES):
                return anc
            if isinstance(anc, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                return None
        return None

    def enclosing_function(self, node: ast.AST) -> ast.FunctionDef | None:
        for anc in self.ancestors(node):
            if isinstance(anc, (ast.FunctionDef, ast.AsyncFunctionDef)):
                return anc
        return None

    def functions(self) -> dict[str, ast.FunctionDef]:
        return {n.name: n for n in ast.walk(self.tree)
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def try_index(source: str) -> SourceIndex | None:
    try:
        return SourceIndex(source)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None


def names_in(node: ast.AST) -> list[str]:
    """Variable names read or written anywhere inside ``node`` (in source order)."""
    found = [n.id for n in ast.walk(node) if isinstance(n, ast.Name)]
    return list(dict.fromkeys(found))


def assigned_names(node: ast.AST) -> list[str]:
    """Simple names that ``node`` (a statement) binds."""
    out: list[str] = []

    def collect(target: ast.AST) -> None:
        if isinstance(target, ast.Name):
            out.append(target.id)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                collect(elt)
        elif isinstance(target, ast.Starred):
            collect(target.value)

    if isinstance(node, ast.Assign):
        for target in node.targets:
            collect(target)
    elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
        collect(node.target)
    elif isinstance(node, (ast.For, ast.AsyncFor)):
        collect(node.target)
    elif isinstance(node, (ast.With, ast.AsyncWith)):
        for item in node.items:
            if item.optional_vars is not None:
                collect(item.optional_vars)
    return list(dict.fromkeys(out))
