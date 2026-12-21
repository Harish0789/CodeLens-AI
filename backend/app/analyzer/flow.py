"""Control-flow graph of a program, emitted as a Mermaid flowchart.

Every node id encodes the source line (``n<line>`` or ``n<line>_<k>``) so the
visualizer can highlight the node that belongs to the current execution step.
"""
from __future__ import annotations

import ast

from .source import SourceIndex

MAX_NODES = 90
Pending = list[tuple[str, str]]  # (node id, edge label) waiting to be connected


def _escape(text: str, limit: int = 46) -> str:
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    for raw, safe in (("&", "#amp;"), ('"', "#quot;"), ("<", "#lt;"), (">", "#gt;"),
                      ("{", "#123;"), ("}", "#125;"), ("|", "#124;"), ("`", "'")):
        text = text.replace(raw, safe)
    return text


class FlowBuilder:
    def __init__(self, index: SourceIndex):
        self.index = index
        self.lines: list[str] = []
        self.used: dict[int, int] = {}
        self.count = 0
        self.loop_stack: list[tuple[str, Pending]] = []  # (header id, break exits)
        self.returns: Pending = []

    def node(self, line: int, text: str, shape: str = "box") -> str:
        k = self.used.get(line, 0)
        self.used[line] = k + 1
        node_id = f"n{line}" if k == 0 else f"n{line}_{k}"
        label = _escape(text)
        wrap = {"box": ('["', '"]'), "decision": ('{"', '"}'), "loop": ('{{"', '"}}'),
                "round": ('(["', '"])'), "io": ('[/"', '"/]')}[shape]
        self.lines.append(f"    {node_id}{wrap[0]}{label}{wrap[1]}")
        self.count += 1
        return node_id

    def connect(self, pending: Pending, target: str, dashed: bool = False) -> None:
        arrow = "-.->" if dashed else "-->"
        for source, label in pending:
            mid = f"{arrow}|{label}|" if label else arrow
            self.lines.append(f"    {source} {mid} {target}")

    def first_line(self, node: ast.stmt) -> str:
        return self.index.line_text(node.lineno).strip().rstrip(":")

    def seq(self, stmts: list[ast.stmt], pending: Pending) -> Pending:
        for stmt in stmts:
            if self.count > MAX_NODES:
                break
            pending = self.stmt(stmt, pending)
        return pending

    def stmt(self, node: ast.stmt, pending: Pending) -> Pending:
        if isinstance(node, ast.If):
            head = self.node(node.lineno, self.index.segment(node.test) + " ?", "decision")
            self.connect(pending, head)
            yes = self.seq(node.body, [(head, "True")])
            no = self.seq(node.orelse, [(head, "False")]) if node.orelse else [(head, "False")]
            return yes + no
        if isinstance(node, (ast.While, ast.For)):
            if isinstance(node, ast.While):
                head = self.node(node.lineno, "while " + self.index.segment(node.test), "loop")
                enter, leave = "True", "False"
            else:
                head = self.node(node.lineno, f"for {self.index.segment(node.target)} in "
                                              f"{self.index.segment(node.iter)}", "loop")
                enter, leave = "next item", "done"
            self.connect(pending, head)
            self.loop_stack.append((head, []))
            body_end = self.seq(node.body, [(head, enter)])
            self.connect(body_end, head)
            _, breaks = self.loop_stack.pop()
            after = self.seq(node.orelse, [(head, leave)]) if node.orelse else [(head, leave)]
            return after + breaks
        if isinstance(node, ast.Break):
            n = self.node(node.lineno, "break")
            self.connect(pending, n)
            if self.loop_stack:
                self.loop_stack[-1][1].append((n, ""))
            return []
        if isinstance(node, ast.Continue):
            n = self.node(node.lineno, "continue")
            self.connect(pending, n)
            if self.loop_stack:
                self.connect([(n, "")], self.loop_stack[-1][0])
            return []
        if isinstance(node, (ast.Return, ast.Raise)):
            n = self.node(node.lineno, self.first_line(node), "round")
            self.connect(pending, n)
            if isinstance(node, ast.Return):
                self.returns.append((n, ""))
            return []
        if isinstance(node, ast.Try):
            start = self.node(node.lineno, "try", "box")
            self.connect(pending, start)
            done = self.seq(node.body, [(start, "")])
            for handler in node.handlers:
                kind = self.index.segment(handler.type) if handler.type else "any error"
                h = self.node(handler.lineno, f"except {kind}", "decision")
                self.connect([(start, "on error")], h, dashed=True)
                done = done + self.seq(handler.body, [(h, "")])
            if node.orelse:
                done = self.seq(node.orelse, done)
            if node.finalbody:
                done = self.seq(node.finalbody, done)
            return done
        if isinstance(node, (ast.With, ast.AsyncWith)):
            head = self.node(node.lineno, self.first_line(node))
            self.connect(pending, head)
            return self.seq(node.body, [(head, "")])
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            word = "class" if isinstance(node, ast.ClassDef) else "def"
            n = self.node(node.lineno, f"{word} {node.name}", "round")
            self.connect(pending, n)
            return [(n, "")]
        text = self.first_line(node)
        is_io = isinstance(node, ast.Expr) and isinstance(node.value, ast.Call) \
            and isinstance(node.value.func, ast.Name) and node.value.func.id == "print"
        is_io = is_io or "input(" in text
        n = self.node(node.lineno, text, "io" if is_io else "box")
        self.connect(pending, n)
        return [(n, "")]


def build_flowchart(index: SourceIndex) -> dict:
    """Return {"mermaid": str, "too_large": bool} for the whole program."""
    builder = FlowBuilder(index)
    out = ["flowchart TD", '    START(["Start"])']
    body = [s for s in index.tree.body]
    ends = builder.seq(body, [("START", "")])
    out.extend(builder.lines)
    out.append('    FINISH(["End"])')
    builder.lines = []
    builder.connect(ends + builder.returns, "FINISH")
    out.extend(builder.lines)

    # each function body becomes its own sub-graph
    for name, fn in index.functions().items():
        if builder.count > MAX_NODES:
            break
        builder.lines, builder.returns, builder.loop_stack = [], [], []
        entry = f"f{fn.lineno}_in"
        exit_id = f"f{fn.lineno}_out"
        params = ", ".join(a.arg for a in fn.args.args)
        sub = [f'    subgraph fn{fn.lineno}["{_escape(name)}({_escape(params)})"]',
               f'    {entry}(["enter {_escape(name)}"])']
        ends = builder.seq(fn.body, [(entry, "")])
        sub.extend(builder.lines)
        sub.append(f'    {exit_id}(["return"])')
        builder.lines = []
        builder.connect(ends + builder.returns, exit_id)
        sub.extend(builder.lines)
        sub.append("    end")
        out.extend(sub)
    return {"mermaid": "\n".join(out), "too_large": builder.count > MAX_NODES}
