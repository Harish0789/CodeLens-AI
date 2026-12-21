"""Trace annotation for the C-family languages (C, C++, Java, JavaScript).

A Python trace is annotated with the help of Python's own syntax tree.  These
languages are traced by their debuggers (see c_trace.py, java_trace.py and
js_trace.py) and arrive here as the same list of steps; what is missing is the
reading of the source.  ``CIndex`` does a light scan of it - enough to know
where each ``if`` / ``for`` / ``while`` is, what its condition says and where
its body starts - and ``annotate`` then adds to every step what the Python
annotator adds: whether a branch was taken, which loop pass it is, a
plain-language note, and the line worked out with its real values.
"""
from __future__ import annotations

import ast
import re

from . import calc

KEYWORDS = {"if", "while", "for", "switch", "catch", "return", "else", "do", "sizeof", "new", "delete",
            "throw", "case", "typeof", "function", "await", "synchronized", "try", "finally"}
CRASHES = {"SegmentationFault", "DivisionByZero", "StackOverflow", "Aborted", "Crash", "IllegalInstruction"}
PRINTS = re.compile(r"\b(printf|puts|putchar|fputs|fprintf|cout|cerr|System\s*\.\s*(?:out|err)\s*\.\s*\w+|"
                    r"console\s*\.\s*(?:log|error|info|warn|table)|process\s*\.\s*stdout\s*\.\s*write)\b")
NULL_WORD = {"c": "NULL", "cpp": "nullptr", "java": "null", "javascript": "null"}
_STRING = re.compile(r'"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'|`(?:[^`\\]|\\.)*`')
_CAST = re.compile(r"\(\s*(?:const\s+)?(?:unsigned\s+|signed\s+)?(?:int|long long|long|short|char|float|double|bool|"
                   r"boolean|size_t|Integer|String|byte)\s*\**\s*\)\s*(?=[\w(\"'])")
_DECLARATION = re.compile(r"^(?:[A-Za-z_][\w:<>,.\[\]\s*&]*?[\s*&>\]])([A-Za-z_]\w*)\s*(?:\[[^\]]*\]\s*)*=(?!=)\s*(.+)$", re.S)
_UNSET = re.compile(r"^[\[({]?\s*\?(?:\s*,\s*\?)*(?:\s*,\s*…)?\s*[\])}]?$")


def blank(source: str) -> str:
    """The source with comments and the insides of string literals replaced by spaces (same length, same lines)."""
    out = list(source)
    i, n = 0, len(source)

    def wipe(a: int, b: int) -> None:
        for k in range(a, b):
            if out[k] != "\n":
                out[k] = " "

    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            end = source.find("\n", i)
            end = n if end == -1 else end
            wipe(i, end)
            i = end
        elif ch == "/" and nxt == "*":
            end = source.find("*/", i + 2)
            end = n if end == -1 else end + 2
            wipe(i, end)
            i = end
        elif ch in "\"'`":
            j = i + 1
            while j < n and source[j] != ch and not (source[j] == "\n" and ch != "`"):
                j += 2 if source[j] == "\\" else 1
            wipe(i + 1, min(j, n))
            i = min(j, n - 1) + 1
        else:
            i += 1
    return "".join(out)


class CIndex:
    """Where the control structures and the functions of a C-family source file are."""

    def __init__(self, source: str, language: str = "c"):
        self.source = source
        self.language = language
        self.lines = source.split("\n")
        self.clean = blank(source)
        self._starts = [0]
        for line in self.lines[:-1]:
            self._starts.append(self._starts[-1] + len(line) + 1)
        self._pair = self._match_braces()
        self.headers: dict[int, dict] = {}
        self.functions: list[dict] = []
        self._scan_headers()
        self._scan_functions()

    # -- positions
    def line_of(self, pos: int) -> int:
        lo, hi = 0, len(self._starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self._starts[mid] <= pos:
                lo = mid
            else:
                hi = mid - 1
        return lo + 1

    def line_text(self, line: int) -> str:
        return self.lines[line - 1] if 0 < line <= len(self.lines) else ""

    def clean_line(self, line: int) -> str:
        if not 0 < line <= len(self.lines):
            return ""
        start = self._starts[line - 1]
        return self.clean[start:start + len(self.lines[line - 1])]

    def _match_braces(self) -> dict[int, int]:
        pairs, stack = {}, []
        for pos, ch in enumerate(self.clean):
            if ch == "{":
                stack.append(pos)
            elif ch == "}" and stack:
                opened = stack.pop()
                pairs[opened] = pos
                pairs[pos] = opened
        return pairs

    def _closing(self, pos: int) -> int:
        """Index of the ``)`` that closes the ``(`` at ``pos`` (-1 when it is never closed)."""
        depth = 0
        for k in range(pos, len(self.clean)):
            if self.clean[k] == "(":
                depth += 1
            elif self.clean[k] == ")":
                depth -= 1
                if depth == 0:
                    return k
        return -1

    def _skip(self, pos: int) -> int:
        while pos < len(self.clean) and self.clean[pos].isspace():
            pos += 1
        return pos

    def _statement_end(self, pos: int) -> int:
        """End of the statement that starts at ``pos``: its ``;`` or the brace that closes its block."""
        depth = 0
        for k in range(pos, len(self.clean)):
            ch = self.clean[k]
            if ch in "([":
                depth += 1
            elif ch in ")]":
                depth -= 1
            elif ch == "{" and depth == 0:
                return self._pair.get(k, len(self.clean) - 1)
            elif ch == ";" and depth == 0:
                return k
        return len(self.clean) - 1

    # -- if / while / for
    def _scan_headers(self) -> None:
        for found in re.finditer(r"\b(if|while|for)\b", self.clean):
            word = found.group(1)
            opened = self._skip(found.end())
            if opened >= len(self.clean) or self.clean[opened] != "(":
                continue
            closed = self._closing(opened)
            if closed == -1:
                continue
            line = self.line_of(found.start())
            inside = self.source[opened + 1:closed]
            inside_clean = self.clean[opened + 1:closed]
            after = self._skip(closed + 1)
            header = {"kind": word, "cond": " ".join(inside.split()), "line": line, "body": None,
                      "end": line, "else": None, "target": None}
            before = self.clean[:found.start()].rstrip()
            if word == "while" and before.endswith("}") and self._is_do(len(before) - 1):
                # do { ... } while (cond);  - the check sits at the bottom, the body above it
                block = self._pair[len(before) - 1]
                first = self._skip(block + 1)
                header.update(kind="dowhile", body=self.line_of(first), end=line)
                self.headers[line] = header
                continue
            if word == "for":
                parts = self._split(inside, inside_clean, ";")
                if len(parts) == 3:
                    header["cond"] = " ".join(parts[1].split())
                else:
                    header["kind"] = "foreach"
                    target = re.match(r"\s*(?:const|let|var|final|auto)?\s*[\w<>\[\],.:&*\s]*?([A-Za-z_]\w*)\s*(?::|\bof\b|\bin\b)",
                                      inside_clean)
                    header["target"] = target.group(1) if target else None
            if after < len(self.clean):
                if self.clean[after] == "{":
                    closing = self._pair.get(after, len(self.clean) - 1)
                    first = self._skip(after + 1)
                    header["body"] = self.line_of(first) if first < closing else None
                    header["end"] = self.line_of(closing)
                    tail = closing + 1
                elif self.clean[after] == ";":
                    tail = after + 1
                else:
                    header["body"] = self.line_of(after)
                    tail = self._statement_end(after) + 1
                    header["end"] = self.line_of(tail - 1)
                if word == "if":
                    nxt = self._skip(tail)
                    if self.clean.startswith("else", nxt) and not (self.clean[nxt + 4:nxt + 5].isalnum() or self.clean[nxt + 4:nxt + 5] == "_"):
                        follows = self._skip(nxt + 4)
                        header["else"] = "else if" if re.match(r"if\b", self.clean[follows:follows + 3]) else "else"
            self.headers.setdefault(line, header)

    def _is_do(self, closing: int) -> bool:
        opened = self._pair.get(closing)
        return opened is not None and bool(re.search(r"\bdo\s*$", self.clean[:opened]))

    @staticmethod
    def _split(text: str, clean: str, sep: str) -> list[str]:
        parts, depth, start = [], 0, 0
        for k, ch in enumerate(clean):
            if ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth -= 1
            elif ch == sep and depth == 0:
                parts.append(text[start:k])
                start = k + 1
        parts.append(text[start:])
        return parts

    # -- functions
    def _scan_functions(self) -> None:
        pattern = re.compile(r"([A-Za-z_~$][\w$~]*)\s*\(")
        for found in pattern.finditer(self.clean):
            name = found.group(1)
            if name in KEYWORDS:
                continue
            closed = self._closing(found.end() - 1)
            if closed == -1:
                continue
            tail = self.clean[closed + 1:closed + 160]
            opened = re.match(r"\s*(?:const\b|noexcept\b|override\b|final\b|throws\s+[\w.,\s]+|:\s*[^{;]*|->\s*[\w:<>&*\s]+)*\s*\{", tail)
            if not opened:
                continue
            before = self.clean[max(0, found.start() - 40):found.start()].rstrip()
            if before.endswith(("=", "return", ",", "(", "&&", "||", "!", "+", "-", "?", ":", ".", "new", "->")):
                if not re.search(r"\bfunction\s*\*?$", before):
                    continue      # a call whose result is used, not a definition
            brace = closed + 1 + opened.end() - 1
            end = self._pair.get(brace)
            if end is None:
                continue
            self.functions.append({"name": name, "line": self.line_of(found.start()), "end": self.line_of(end)})
        for found in re.finditer(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:\([^()]*\)|[A-Za-z_$][\w$]*)\s*=>\s*\{",
                                 self.clean):
            brace = found.end() - 1
            end = self._pair.get(brace)
            if end is not None:
                self.functions.append({"name": found.group(1), "line": self.line_of(found.start()), "end": self.line_of(end)})
        self.functions.sort(key=lambda f: f["line"])

    def function_at(self, line: int) -> dict | None:
        inside = [f for f in self.functions if f["line"] <= line <= f["end"]]
        return max(inside, key=lambda f: f["line"]) if inside else None

    def loops(self) -> list[dict]:
        """The loops whose passes can be told apart in a trace: the body has lines of its own."""
        return [h for h in self.headers.values()
                if h["kind"] in ("for", "foreach", "while") and h["body"] and h["body"] != h["line"]]


# ------------------------------------------------------- C-like text as Python
def _outside_strings(text: str, change) -> str:
    out, last = [], 0
    for found in _STRING.finditer(text):
        out.append(change(text[last:found.start()]))
        literal = found.group(0)
        out.append(literal if literal[0] != "`" else '"' + literal[1:-1].replace('"', '\\"') + '"')
        last = found.end()
    out.append(change(text[last:]))
    return "".join(out)


def _expression(text: str) -> str:
    """A C-family expression rewritten so that Python's parser reads it the same way."""
    def change(part: str) -> str:
        part = part.replace("->", ".").replace("::", ".")
        part = part.replace("===", "==").replace("!==", "!=")
        part = part.replace("&&", " and ").replace("||", " or ")
        part = re.sub(r"!(?!=)", " not ", part)
        part = re.sub(r"\b(NULL|nullptr|null|undefined)\b", "None", part)
        part = re.sub(r"\btrue\b", "True", part)
        part = re.sub(r"\bfalse\b", "False", part)
        part = _CAST.sub("", part)
        part = re.sub(r"\bnew\s+", "", part)
        part = re.sub(r"(?<![\w)\]])&(?=\s*[A-Za-z_])", "", part)          # address-of
        part = re.sub(r"(?<=\d)(?:[uU]?[lL]{1,2}|[fFuU])\b", "", part)     # 10L, 2.5f
        return part
    return " ".join(_outside_strings(text, change).split())


def _parse(text: str) -> ast.stmt | None:
    try:
        body = ast.parse(text).body
    except (SyntaxError, ValueError, MemoryError, RecursionError):
        return None
    return body[0] if len(body) == 1 else None


def pythonish(line: str, header: dict | None = None) -> ast.stmt | None:
    """The statement on ``line`` as a Python statement, when it is simple enough to be read that way."""
    if header is not None:
        cond = header.get("cond")
        if not cond or header["kind"] == "foreach":
            return None
        word = "if" if header["kind"] == "if" else "while"
        return _parse(f"{word} {_expression(cond)}:\n    pass")
    text = blank_comment(line).strip()
    text = re.sub(r"^\}\s*", "", text)
    text = text.rstrip("{").strip().rstrip(";").strip()
    if not text or text in ("{", "}"):
        return None
    if re.match(r"return\b", text):
        value = text[6:].strip()
        node = _parse(f"def _f():\n    return {_expression(value)}" if value else "def _f():\n    return")
        return node.body[0] if isinstance(node, ast.FunctionDef) else None
    bump = re.match(r"^(?:(\+\+|--)\s*([\w.\[\]>\-\s]+?)|([\w.\[\]>\-\s]+?)\s*(\+\+|--))$", text)
    if bump:
        target, op = (bump.group(2), bump.group(1)) if bump.group(1) else (bump.group(3), bump.group(4))
        return _parse(f"{_expression(target)} {'+' if op == '++' else '-'}= 1")
    node = _parse(_expression(text))
    if isinstance(node, (ast.Assign, ast.AugAssign)):
        target = node.targets[0] if isinstance(node, ast.Assign) else node.target
        if isinstance(target, ast.Starred) or text.split("=", 1)[-1].lstrip().startswith("{"):
            return None                      # `*p = 5` writes through a pointer: Python has no such thing
        return node
    declared = _DECLARATION.match(text)
    if declared and "," not in _STRING.sub("", declared.group(2)).split("(")[0]:
        value = declared.group(2).strip()
        if value.startswith("{"):
            return None                      # an initialiser list: the table shows the array itself
        made = _parse(f"{declared.group(1)} = {_expression(value)}")
        return made if isinstance(made, ast.Assign) else None
    return None


def blank_comment(line: str) -> str:
    cut = None
    for found in re.finditer(r"//", line):
        if not any(m.start() < found.start() < m.end() for m in _STRING.finditer(line)):
            cut = found.start()
            break
    return line if cut is None else line[:cut]


def native(text: str | None, language: str) -> str | None:
    """A worked calculation written by the Python-side helper, put back into the language's own words."""
    if not text:
        return text

    def change(part: str) -> str:
        part = re.sub(r"\band\b", "&&", part)
        part = re.sub(r"\bor\b", "||", part)
        part = re.sub(r"\bnot\s+", "!", part)
        part = re.sub(r"\bTrue\b", "true", part)
        part = re.sub(r"\bFalse\b", "false", part)
        part = re.sub(r"\bNone\b", NULL_WORD.get(language, "null"), part)
        return part
    out, last = [], 0
    for found in re.finditer(r"'(?:[^'\\\n]|\\.)*'", text):
        out.append(change(text[last:found.start()]))
        literal = found.group(0)
        single = len(literal) == 3 or (len(literal) == 4 and literal[1] == "\\")
        keep = single and language != "javascript"      # 'a' is a character; anything longer is text
        out.append(literal if keep else '"' + literal[1:-1].replace('"', '\\"') + '"')
        last = found.end()
    out.append(change(text[last:]))
    shown = "".join(out)
    while True:      # `head = NULL = NULL` says nothing twice
        again = re.sub(r"^(.*?) = (.+?) = \2$", r"\1 = \2", shown)
        if again == shown:
            return shown
        shown = again


# ------------------------------------------------------------------- notes
def _frame(step: dict, fid: int) -> dict | None:
    return next((f for f in step["stack"] if f.get("id") == fid), None)


def _own_locals(step: dict) -> dict:
    frame = _frame(step, step["fid"]) or (step["stack"][-1] if step["stack"] else {})
    return frame.get("locals", {})


def _visible(step: dict) -> dict:
    """The globals and the running function's own variables: what a line can read and change."""
    module = step["stack"][0].get("locals", {}) if step["stack"] and step["stack"][0].get("id") == 0 else {}
    return {**module, **_own_locals(step)}


def _unset(text: str | None) -> bool:
    return bool(text) and bool(_UNSET.match(text))


def _changes(step: dict) -> list[str]:
    phrases = []
    told = set()
    # the object a method works on is `this` inside it and has its own name outside: say it once
    ordered = sorted(step["changes"], key=lambda ch: ch["name"] in ("this", "self"))
    for ch in ordered:
        if ch["kind"] in ("param", "del") or ch["type"] in ("function", "class", "module"):
            continue      # a block's variables simply go out of scope: not worth a sentence
        if ch["kind"] == "upd" and len(ch["after"]) > 3:
            if (ch["before"], ch["after"]) in told:
                continue
            told.add((ch["before"], ch["after"]))
        if ch["kind"] == "new":
            if _unset(ch["after"]):
                phrases.append(f"`{ch['name']}` is declared (no value yet)")
            else:
                phrases.append(f"`{ch['name']}` is created with the value {ch['after']}")
        elif _unset(ch["before"]):
            phrases.append(f"`{ch['name']}` is set to {ch['after']}")
        else:
            phrases.append(f"`{ch['name']}` changes from {ch['before']} to {ch['after']}")
    return phrases


def _sentence(parts: list[str]) -> str:
    text = "; ".join(parts)
    return text[0].upper() + text[1:] + "."


def _printed(text: str) -> str:
    shown = text.rstrip("\n")
    return shown if len(shown) <= 120 else shown[:119] + "…"


def _call(step: dict) -> str:
    top = step["stack"][-1] if step["stack"] else {}
    args = ", ".join(f"{k}={v['r']}" for k, v in top.get("locals", {}).items() if k != "this")
    return f"Calls `{step['calls']}({args})` - a new frame is pushed onto the call stack."


def _header_note(step: dict, header: dict) -> str:
    cond, kind = header["cond"], header["kind"]
    if "branch" not in step:
        return f"Checks `{cond}`." if cond else "Starts the next pass of the loop."
    taken = step["branch"]
    if kind == "foreach":
        if not taken:
            return "There are no more items, so the loop ends."
        value = _own_locals(step).get(header["target"] or "")
        shown = f"`{header['target']}` = {value['r']}" if value else "the next item is taken"
        return f"Loop pass {step.get('iter', '?')}: {shown}."
    if kind == "for":
        if not cond:
            return f"Loop pass {step.get('iter', '?')} starts." if taken else "The loop ends."
        return (f"Loop check `{cond}` is true, so the body runs (pass {step.get('iter', '?')})." if taken
                else f"Loop check `{cond}` is false, so the loop ends.")
    if kind == "while":
        return (f"Condition `{cond}` is true, so the loop body runs (pass {step.get('iter', '?')})." if taken
                else f"Condition `{cond}` is false, so the loop ends.")
    if kind == "dowhile":
        return (f"Condition `{cond}` is true, so the loop body runs again." if taken
                else f"Condition `{cond}` is false, so the loop ends.")
    if taken:
        return f"Condition `{cond}` is true, so its block runs."
    if header["else"] == "else if":
        return f"Condition `{cond}` is false, so the next `else if` is checked."
    if header["else"] == "else":
        return f"Condition `{cond}` is false, so the `else` branch runs."
    return f"Condition `{cond}` is false, so its block is skipped."


def _line_note(step: dict, index: CIndex, printed: str, read: list[str], statement: ast.stmt | None = None) -> str:
    if step.get("calls"):
        return _call(step)
    header = index.headers.get(step["line"])
    if header is not None:
        return _header_note(step, header)
    code = index.clean_line(step["line"]).strip()
    if re.match(r"break\s*;", code):
        return "`break` leaves the loop immediately."
    if re.match(r"continue\s*;", code):
        return "`continue` skips the rest of the body and goes to the next pass."
    if re.match(r"\}?\s*catch\b", code):
        return "The exception is caught here, so the program keeps running."
    loaded = re.search(r"\brequire\s*\(\s*['\"]([^'\"]+)", index.line_text(step["line"]))
    if loaded and not step.get("calls"):
        return f"Loads `{loaded.group(1)}` so the program can use it."
    changes = _changes(step)
    prefix = ""
    if read:
        prefix = "Reads the input " + ", ".join(f"`{r}`" for r in read) + ". "
        printed = ""      # the echo of what was typed is not output worth narrating
    if PRINTS.search(code) and not changes:
        return prefix + (f"Prints: {_printed(printed)}" if printed.strip() else "Prints an empty line." if printed else "Prints nothing visible.")
    if re.match(r"return\b", code) and len([f for f in step["stack"] if "id" in f]) <= 2:
        return "`%s` returns: the program ends here." % step["func"]
    kept = None
    if not changes and isinstance(statement, (ast.Assign, ast.AugAssign)):
        target = statement.targets[0] if isinstance(statement, ast.Assign) else statement.target
        value = _visible(step).get(target.id) if isinstance(target, ast.Name) else None
        if value is not None and len(value["r"]) <= 40:
            kept = f"`{target.id}` keeps the value {value['r']} (assigned again, same value)."
    text = _sentence(changes) if changes else kept or ("" if prefix else "Executes this line.")
    if printed:
        text += f" Prints: {_printed(printed)}"
    return (prefix + text).strip()


def _note(step: dict, index: CIndex, printed: str, read: list[str], statement: ast.stmt | None = None) -> str:
    event = step["event"]
    if event == "exception":
        exc = step["exc"]
        if exc["type"] in CRASHES:
            return f"The program stops here: {exc['msg']}"
        return f"Throws {exc['type']}" + (f": {exc['msg']}" if exc.get("msg") else ".")
    if event == "resume":
        parts = _changes(step)
        text = f"Back in `{step['func']}`, line {step['line']} finishes"
        text += (": " + "; ".join(parts) + ".") if parts else "."
        if printed:
            text += f" Prints: {_printed(printed)}"
        if step.get("calls"):
            text += " " + _call(step)
        return text
    if event == "return":
        ret = step.get("ret")
        gives = f"returns {ret['r']}" if ret and ret.get("r") not in ("void", "undefined", "None") else "finishes"
        tail = f"`{step['func']}` {gives} and its frame is removed from the call stack."
        code = index.clean_line(step["line"]).strip()
        if re.search(r"\breturn\b", code) or not code or code == "}":
            return tail
        return _line_note(step, index, printed, read, statement) + " Then " + tail
    return _line_note(step, index, printed, read, statement)


def annotate(steps: list[dict], source: str, language: str, stdout: str, inputs: list[str],
             complete: bool) -> None:
    """Add branch decisions, loop pass numbers, notes and worked calculations to the steps of a trace."""
    index = CIndex(source, language)
    last_seen: dict[int, int] = {}
    next_same = [-1] * len(steps)
    for k in range(len(steps) - 1, -1, -1):
        next_same[k] = last_seen.get(steps[k]["fid"], -1)
        last_seen[steps[k]["fid"]] = k

    passes: dict[tuple[int, int], int] = {}
    prev_out = prev_inp = 0
    for k, step in enumerate(steps):
        header = index.headers.get(step["line"])
        body = header["body"] if header else None
        if header and body and body != step["line"]:
            if step["event"] == "return":
                step["branch"] = False     # the test failed and nothing follows it: the function ends here
            elif step["event"] == "line":
                j = next_same[k]
                while j != -1 and steps[j]["event"] == "resume" and steps[j]["line"] == step["line"]:
                    j = next_same[j]
                taken = j != -1 and steps[j]["line"] == body
                if j != -1 or complete:
                    step["branch"] = taken
                if header["kind"] != "if" and taken:
                    key = (step["fid"], step["line"])
                    passes[key] = passes.get(key, 0) + 1
                    step["iter"] = passes[key]
        read = inputs[prev_inp:step["inp"]]
        try:
            text = index.line_text(step["line"])
            statement = None if re.search(r"\brequire\s*\(", text) else pythonish(text, header)
        except Exception:
            statement = None
        step["note"] = _note(step, index, stdout[prev_out:step["out"]], read, statement)
        try:
            if step["event"] == "resume" and not step.get("calls"):
                worked = calc.describe_resume(step, statement, _visible(step)) if statement is not None else None
            elif header and header["kind"] == "for":
                # `i++` runs before the check, so the check is worked with the counter as it is afterwards
                worked = calc.describe(step, statement, _visible(step), _visible(step)) if step.get("branch") else None
            else:
                worked = calc.describe(step, statement, step.get("_env", {}), _visible(step))
            worked = native(worked, language)
        except Exception:
            worked = None      # an odd line must not cost the learner the whole trace
        if worked:
            step["calc"] = worked
        prev_out, prev_inp = step["out"], step["inp"]
