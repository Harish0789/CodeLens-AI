"""The agent's learning element: a data structure it has no card for is learned once and remembered.

In the terms of a learning agent (Russell & Norvig):

    performance element  the recogniser - built-in shape rules (structures.py) plus the learned cards
    teacher              a language model, asked only when no rule and no card names a class
    critic               the trace - what the model claims is compared with what the program did
    learning element     save() - a claim that survived the critic becomes a card in the knowledge file

The model is replaceable: whichever LLM brain is configured answers (Claude, or any server that speaks
the OpenAI chat protocol, such as Ollama). Nothing is trained - the model stays as it is; what grows is
the agent's own knowledge, a JSON file a person can read, edit or delete. Once a card is saved the
rule-based agent recognises that structure by itself, with no model running.
"""
from __future__ import annotations

import ast
import json
import re
import time
import urllib.error
import urllib.request
import uuid
from typing import Callable

from .. import config
from ..analyzer.source import SourceIndex
from . import structures

VIEWS = ("stack", "queue", "heap", "array", "table", "buckets", "grid", "linked", "tree", "graph", "object")
BEHAVIOURS = ("lifo", "fifo", "priority", "sorted", "none")
NEEDS_SEQUENCE = {"stack", "queue", "heap", "array", "buckets", "grid"}
MAX_CARDS = 200
PENDING: dict[str, dict] = {}     # proposals waiting for the learner's decision, by id


class TeacherError(RuntimeError):
    """No model could be asked; the message is safe to show to the learner."""


# ------------------------------------------------------------------ knowledge
def knowledge_path():
    return config.DATA_DIR / "learned_structures.json"


def cards() -> list[dict]:
    path = knowledge_path()
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [c for c in data if isinstance(c, dict) and c.get("id") and c.get("name")]


def _write(items: list[dict]) -> None:
    path = knowledge_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(items[-MAX_CARDS:], ensure_ascii=False, indent=2), encoding="utf-8")


def forget(card_id: str) -> bool:
    items = cards()
    kept = [c for c in items if c["id"] != card_id]
    if len(kept) == len(items):
        return False
    _write(kept)
    return True


# ------------------------------------------------------------- what is known
def kind_of_attr(value: dict) -> str:
    if value.get("t") == "NoneType":
        return "none"
    if "attrs" in value or value.get("t") == "object":
        return "object"
    if "entries" in value or value.get("t") in ("dict", "defaultdict", "OrderedDict", "Counter"):
        return "dict"
    if "items" in value:
        return "set" if value.get("t") in ("set", "frozenset") else "list"
    return "value"


def class_facts(index: SourceIndex) -> dict[str, dict]:
    """Per class in the program: its methods and its source text."""
    facts = {}
    for node in ast.walk(index.tree):
        if isinstance(node, ast.ClassDef):
            methods = [n.name for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
            facts[node.name] = {"methods": [m for m in methods if not (m.startswith("__") and m != "__init__")],
                                "source": "\n".join(index.lines[node.lineno - 1:node.end_lineno]),
                                "line": node.lineno}
    return facts


def _behaviour_names(methods: list[str]) -> set[str]:
    return {m.lower().strip("_") for m in methods if m != "__init__"}


def signature(cls: str, methods: list[str], value: dict) -> dict:
    return {"cls": cls, "methods": sorted(_behaviour_names(methods)),
            "attrs": {name: kind_of_attr(v) for name, v in value.get("attrs", {}).items()}}


def match(card: dict, sig: dict) -> str | None:
    """The attribute of this class that plays the role of the card's field, or None if the card does not fit."""
    known = card.get("signature", {})
    field, kind = card.get("field", ""), known.get("attrs", {}).get(card.get("field", ""))
    same_kind = [name for name, k in sig["attrs"].items() if k == kind]
    if known.get("cls", "").lower() == sig["cls"].lower():
        return field if sig["attrs"].get(field) == kind else (same_kind[0] if len(same_kind) == 1 else None)
    # another class that does the same things: most of the method names agree, and one attribute has the same role
    mine, theirs = set(sig["methods"]), set(known.get("methods", []))
    if len(mine & theirs) >= 2 and len(mine & theirs) / max(len(mine | theirs), 1) >= 0.6 and len(same_kind) == 1:
        return same_kind[0]
    return None


def _objects(variables: dict):
    """(variable, value) for every object of a learner-defined class among these variables."""
    for name, value in variables.items():
        if "attrs" in value and not value.get("ref") and name != "self":
            yield name, value


def _by_behaviour(name: str, value: dict, methods: list[str], steps: list[dict] | None) -> dict | None:
    """A class that wraps one sequence and was seen behaving as a stack or a queue.

    This needs no card and no model: where items were added and removed is read off the trace. When
    the run removed nothing, the usual method names decide (push/pop, enqueue/dequeue).
    """
    cls = value.get("cls", "")
    sequences = [n for n, v in value["attrs"].items() if kind_of_attr(v) == "list"]
    if len(sequences) != 1 or structures.kind_of(value):
        return None
    field = sequences[0]
    p = profile(history(steps or [], cls, field, methods))
    seen = observed(p)
    if seen == "none":
        return None   # nothing left the sequence in this run, or it is rearranged: behaviour not established
    kind = "stack" if seen == "lifo" else "queue"
    removed = p["removes_end"] + p["removes_front"]
    if seen == "lifo":
        front = "start" if p["adds_front"] and not p["adds_end"] else "end"
        proof = (f"In this run {p['adds_end'] + p['adds_front']} item(s) were put on and {removed} taken off, "
                 f"always at the same end: last in, first out.")
    else:
        front = "end" if p["removes_end"] and not p["removes_front"] else "start"
        proof = (f"In this run {p['adds_end'] + p['adds_front']} item(s) joined at one end and {removed} left "
                 f"from the other: first in, first out.")
    held = value["attrs"][field]
    size = held.get("len", len(held.get("items", [])))
    return {"name": name, "variable": name, "holder": None, "value": value, "kind": kind, "nodes": size,
            "height": None, "text": f"{kind} with {size} item(s)",
            "facts": [f"{size} item(s) at the end of the run, kept in `.{field}` (class `{cls}`).", proof],
            "builtin": kind, "view": kind, "field": field, "front": front}


def recognise(variables: dict, classes: dict[str, dict], steps: list[dict] | None = None) -> list[dict]:
    """Structures among these variables named by a learned card, or recognised by how they behaved."""
    known = cards()
    found, seen = [], set()
    for name, value in _objects(variables):
        cls = value.get("cls", "")
        if cls not in classes or value.get("id") in seen:
            continue
        sig = signature(cls, classes[cls]["methods"], value)
        behaved = _by_behaviour(name, value, classes[cls]["methods"], steps)
        if behaved and not any(match(card, sig) for card in known):
            seen.add(value.get("id"))
            found.append(behaved)
            continue
        for card in known:
            field = match(card, sig)
            if field is None:
                continue
            seen.add(value.get("id"))
            held = value["attrs"].get(field, {})
            size = held.get("len", len(held.get("items", held.get("entries", []))))
            found.append({"name": name, "variable": name, "holder": None, "value": value,
                          "kind": card["name"], "nodes": size, "height": None,
                          "text": f"{card['name']} with {size} item(s)",
                          "facts": [card["idea"], f"{size} item(s) at the end of the run, kept in `.{field}`."],
                          "learned": card["id"], "view": card["view"], "field": field,
                          "front": card.get("front", "end")})
            break
    return found


def candidates(variables: dict, classes: dict[str, dict], steps: list[dict] | None = None) -> list[dict]:
    """Objects that look like a data structure but that no rule and no card can name."""
    recognised = {item["value"].get("cls") for item in recognise(variables, classes, steps)}
    out, seen = [], set()
    for name, value in _objects(variables):
        cls = value.get("cls", "")
        if cls not in classes or cls in seen or cls in recognised or structures.kind_of(value):
            continue
        kinds = {kind_of_attr(v) for v in value["attrs"].values()}
        behaves = bool(_behaviour_names(classes[cls]["methods"]))
        if behaves and kinds & {"list", "dict", "set", "object"}:
            seen.add(cls)
            out.append({"variable": name, "cls": cls, "methods": classes[cls]["methods"],
                        "attrs": {n: kind_of_attr(v) for n, v in value["attrs"].items()}})
    return out


def class_views(code: str, variables: dict, steps: list[dict] | None = None) -> dict[str, dict]:
    """{class name: how to draw it} for the classes of this program the agent can name."""
    try:
        classes = class_facts(SourceIndex(code))
    except (SyntaxError, ValueError, RecursionError):
        return {}
    return {item["value"]["cls"]: {"name": item["kind"], "view": item["view"], "field": item["field"],
                                   "front": item["front"], "card": item.get("learned")}
            for item in recognise(variables, classes, steps)}


# ---------------------------------------------------------------- the critic
def _literal(text: str):
    try:
        return ast.literal_eval(text)
    except (ValueError, SyntaxError, MemoryError, RecursionError):
        return text


def _ordered(values: list, test: Callable) -> bool | None:
    try:
        return all(test(values, i) for i in range(len(values)))
    except TypeError:
        return None


def history(steps: list[dict], cls: str, field: str, methods: list[str] | None = None) -> list[tuple]:
    """The states the field of an object of this class settled in, in order.

    A state is taken only between calls of the class's own methods: half-way through `push` a heap
    is out of order for a moment, and that moment says nothing about the structure.
    """
    seen: dict = {}
    states: list[tuple] = []
    inside = set(methods or [])
    for step in steps:
        if step.get("func") in inside:
            continue
        for frame in step.get("stack", []):
            for value in frame.get("locals", {}).values():
                if value.get("cls") != cls or "attrs" not in value:
                    continue
                held = value["attrs"].get(field)
                if not held or "items" not in held:
                    continue
                state = tuple(x["r"] for x in held["items"])
                if seen.get(value.get("id")) != state:
                    seen[value.get("id")] = state
                    states.append(state)
    return states


def profile(states: list[tuple]) -> dict:
    """What the program was seen doing to the sequence: where items were added and removed, and its order."""
    p = {"adds_end": 0, "adds_front": 0, "removes_end": 0, "removes_front": 0, "other": 0, "largest": 0}
    for before, after in zip(states, states[1:]):
        if len(after) == len(before) + 1 and after[:-1] == before:
            p["adds_end"] += 1
        elif len(after) == len(before) + 1 and after[1:] == before:
            p["adds_front"] += 1
        elif len(after) == len(before) - 1 and before[:-1] == after:
            p["removes_end"] += 1
        elif len(after) == len(before) - 1 and before[1:] == after:
            p["removes_front"] += 1
        else:
            p["other"] += 1
    big = [[_literal(x) for x in s] for s in states if len(s) >= 3]
    p["largest"] = max((len(s) for s in states), default=0)
    p["sorted"] = all(_ordered(s, lambda v, i: i == 0 or v[i - 1] <= v[i]) for s in big) if big else None
    p["min_heap"] = all(_ordered(s, lambda v, i: i == 0 or v[(i - 1) // 2] <= v[i]) for s in big) if big else None
    p["max_heap"] = all(_ordered(s, lambda v, i: i == 0 or v[(i - 1) // 2] >= v[i]) for s in big) if big else None
    return p


def observed(p: dict) -> str:
    """'lifo' / 'fifo' when items were only ever added and removed at the ends, in that pattern."""
    if p["other"]:
        return "none"   # the class also rearranges its items (a heap, a sorted list): not a plain stack or queue
    one_end = p["removes_end"] and not p["removes_front"] and not p["adds_front"]
    other_end = p["removes_front"] and p["adds_front"] and not p["removes_end"] and not p["adds_end"]
    if one_end or other_end:
        return "lifo"
    if (p["removes_front"] and p["adds_end"] and not p["removes_end"]) or \
            (p["removes_end"] and p["adds_front"] and not p["removes_front"]):
        return "fifo"
    return "none"


def criticise(card: dict, value: dict, steps: list[dict], methods: list[str] | None = None) -> list[dict]:
    """Compare what the teacher claims with what the run shows. Each check is confirmed, contradicted or unseen."""
    checks = []
    attrs = value.get("attrs", {})
    field, view, claim = card["field"], card["view"], card["behaviour"]
    if field not in attrs:
        return [{"claim": f"the data is kept in `.{field}`", "result": "contradicted",
                 "evidence": f"`{value.get('cls')}` objects have no attribute `{field}`; they have "
                             + ", ".join(f"`{a}`" for a in attrs) + "."}]
    kind = kind_of_attr(attrs[field])
    fits = kind == "list" if view in NEEDS_SEQUENCE else kind == "dict" if view == "table" else True
    checks.append({"claim": f"the items are kept in `.{field}`",
                   "result": "confirmed" if fits else "contradicted",
                   "evidence": f"`.{field}` held a {kind} throughout the run"
                               + ("." if fits else f", which cannot be drawn as a {view}.")})
    if kind != "list":
        return checks
    states = history(steps, value.get("cls", ""), field, methods)
    p = profile(states)
    removed = p["removes_end"] + p["removes_front"]
    seen = "lifo" if p["removes_end"] and not p["removes_front"] and p["adds_end"] and not p["adds_front"] else \
        "fifo" if p["removes_front"] and not p["removes_end"] and p["adds_end"] else observed(p)
    where = (f"{p['adds_end'] + p['adds_front']} item(s) were added and {removed} removed: "
             f"{p['removes_end']} from the end, {p['removes_front']} from the front.")
    if claim in ("lifo", "fifo"):
        text = ("the item added last is the first to leave (LIFO)" if claim == "lifo"
                else "the item added first is the first to leave (FIFO)")
        result = "unseen" if not removed else "confirmed" if seen == claim else "contradicted"
        checks.append({"claim": text, "result": result,
                       "evidence": where if removed else "Nothing was removed in this run, so the order of "
                                                         "leaving could not be observed."})
    elif claim == "priority":
        heap = p["min_heap"] or p["max_heap"]
        result = "unseen" if p["min_heap"] is None else "confirmed" if heap else "unseen"
        order = "smallest" if p["min_heap"] else "largest"
        checks.append({"claim": "the item with the best priority is always the next to leave",
                       "result": result,
                       "evidence": (f"In every state with three or more items, each item was no better than its "
                                    f"parent at position (i - 1) // 2: the {order} item was always first.")
                       if heap else "The run never held three or more items in heap order, so this was not observed."})
    elif claim == "sorted":
        result = "unseen" if p["sorted"] is None else "confirmed" if p["sorted"] else "contradicted"
        checks.append({"claim": "the items are kept in sorted order", "result": result,
                       "evidence": "Every state with three or more items was in ascending order." if p["sorted"]
                       else "At least one state of the list was not in ascending order." if p["sorted"] is False
                       else "The list never held three or more items."})
    return checks


# --------------------------------------------------------------- the teacher
SYSTEM = """\
You help a rule-based teaching tool recognise a data structure it has no entry for. You are given one \
Python class written by a student, the program that uses it, and measurements from actually running it.

Decide what data structure the class implements and describe it for a beginner. Base the answer on the \
code and the measurements; when the measurements show where items were added and removed, they outrank \
what the names suggest. If the class is just a record of values (a point, a student) and not a data \
structure, say so.

Reply with one JSON object and nothing else:
{
  "is_data_structure": true or false,
  "name": "its usual name, lower case, e.g. stack, queue, min-heap, hash table, circular buffer",
  "idea": "one sentence: the rule that defines this structure",
  "how": ["3 to 5 short steps: how it works, in plain words"],
  "notes": ["2 to 4 things worth remembering, including the cost of its main operations"],
  "complexity": "one sentence on the time its main operations take",
  "field": "the attribute of the class that holds the items",
  "view": "the best way to draw that attribute: one of stack, queue, heap, array, table, buckets, grid, linked, tree, graph, object",
  "behaviour": "one of lifo, fifo, priority, sorted, none",
  "front": "start or end: which end of the sequence is the top of the stack / the front of the queue"
}"""


def teacher() -> tuple[str, str] | None:
    """(brain id, label) of the model that would be asked, or None when no model is set up."""
    preferred = config.preferred_brain()
    local_ok = config.local_llm_status()[0]
    if preferred == "local" and local_ok:
        return "local", f"{config.local_model()} (local)"
    if config.claude_configured():
        return "claude", f"Claude ({config.claude_model()})"
    if local_ok:
        return "local", f"{config.local_model()} (local)"
    return None


def _ask_local(system: str, user: str) -> str:
    body = json.dumps({"model": config.local_model(), "temperature": 0.1, "stream": False,
                       "response_format": {"type": "json_object"},
                       "messages": [{"role": "system", "content": system},
                                    {"role": "user", "content": user}]}).encode("utf-8")
    request = urllib.request.Request(config.local_url() + "/chat/completions", data=body,
                                     headers={"Content-Type": "application/json"})
    if config.local_key():
        request.add_header("Authorization", "Bearer " + config.local_key())
    try:
        with urllib.request.urlopen(request, timeout=180) as response:
            return json.load(response)["choices"][0]["message"]["content"] or ""
    except urllib.error.HTTPError as exc:
        raise TeacherError(f"The local model server answered with an error ({exc.code}).") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise TeacherError(f"Could not reach the local model server at {config.local_url()}.") from exc
    except (KeyError, IndexError, ValueError) as exc:
        raise TeacherError("The local model server sent a reply in an unexpected format.") from exc


def _ask_claude(system: str, user: str) -> str:
    import anthropic

    try:
        client = anthropic.Anthropic()
        reply = client.messages.create(model=config.claude_model(), max_tokens=2000, system=system,
                                       messages=[{"role": "user", "content": user}])
    except anthropic.APIStatusError as exc:
        raise TeacherError(f"The Anthropic API returned an error ({exc.status_code}).") from exc
    except anthropic.AnthropicError as exc:
        raise TeacherError("Could not reach the Anthropic API.") from exc
    return "".join(block.text for block in reply.content if getattr(block, "type", "") == "text")


def ask(system: str, user: str) -> tuple[str, str]:
    """(reply text, label of the model) from whichever language model is configured."""
    chosen = teacher()
    if chosen is None:
        raise TeacherError("No language model is set up. Start Ollama (or add an API key in backend/.env) "
                           "and the agent can ask what this structure is.")
    brain, label = chosen
    return (_ask_claude if brain == "claude" else _ask_local)(system, user), label


def _json(text: str) -> dict | None:
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(text[start:end + 1], strict=False)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _clean(text, limit: int = 260) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()[:limit]


def _sentence(text) -> str:
    cleaned = _clean(text)
    return cleaned[:1].upper() + cleaned[1:]


def _lines(value, most: int) -> list[str]:
    items = value if isinstance(value, list) else [value] if value else []
    return [t for t in (_sentence(x) for x in items[:most]) if t]


def propose(code: str, trace: dict, variable: str | None = None,
            asker: Callable[[str, str], tuple[str, str]] | None = None) -> dict:
    """Ask the teacher about one unknown structure and let the critic check the answer. Nothing is saved."""
    asker = asker or ask
    index = SourceIndex(code)
    classes = class_facts(index)
    variables = _all_variables(trace)
    unknown = candidates(variables, classes, trace.get("steps"))
    target = next((c for c in unknown if c["variable"] == variable), unknown[0] if unknown else None)
    if target is None:
        return {"ok": False, "message": "There is no unrecognised data structure in this program."}
    value = variables[target["variable"]]
    cls = target["cls"]
    lists = [name for name, kind in target["attrs"].items() if kind == "list"]
    measured = []
    for name in lists:
        p = profile(history(trace["steps"], cls, name, classes[cls]["methods"]))
        line = (f"`.{name}` (a list): {p['adds_end']} item(s) added at the end, {p['adds_front']} at the "
                f"front; {p['removes_end']} removed from the end, {p['removes_front']} from the front; "
                f"{p['other']} other change(s); largest size {p['largest']}")
        if p["other"]:  # order only means something when the class itself rearranged the items
            line += f"; always sorted: {p['sorted']}; always in min-heap order: {p['min_heap']}"
        measured.append(line)
    numbered = "\n".join(f"{i:>3} | {line}" for i, line in enumerate(code.splitlines()[:160], 1))
    user = "\n\n".join([
        f"The class to identify is `{cls}` (the variable `{target['variable']}` holds one).",
        "<class>\n" + classes[cls]["source"] + "\n</class>",
        "<program>\n" + numbered + "\n</program>",
        "Measured in a real run of the program:",
        "- attributes at the end: " + ", ".join(f"`.{n}` = {v['r'][:80]}" for n, v in value["attrs"].items()),
        *(f"- {m}" for m in measured),
        f"- output: {trace['stdout'].strip()[:300] or '(nothing printed)'}",
    ])
    text, label = asker(SYSTEM, user)
    data = _json(text)
    if data is None:
        return {"ok": False, "message": f"{label} did not answer in the expected form. Try again."}
    if data.get("is_data_structure") is False:
        return {"ok": True, "structure": False, "teacher": label, "cls": cls, "variable": target["variable"],
                "message": f"{label} sees `{cls}` as a plain record of values, not a data structure. "
                           f"Nothing needs to be learned."}
    field = _clean(data.get("field"), 60).lstrip(".")
    if field not in value["attrs"] and len(lists) == 1:
        field = lists[0]          # a model that names the wrong attribute is corrected by the only candidate
    view = _clean(data.get("view"), 20).lower()
    behaviour = _clean(data.get("behaviour"), 20).lower()
    card = {"name": _clean(data.get("name"), 60).lower() or cls.lower(),
            "idea": _sentence(data.get("idea")), "how": _lines(data.get("how"), 5),
            "notes": _lines(data.get("notes"), 4), "complexity": _sentence(data.get("complexity")),
            "field": field, "view": view if view in VIEWS else "object",
            "behaviour": behaviour if behaviour in BEHAVIOURS else "none",
            "front": "start" if _clean(data.get("front"), 10).lower() == "start" else "end"}
    if card["behaviour"] == "none" and ("heap" in card["name"] or "priority" in card["name"]):
        card["behaviour"] = "priority"   # the name makes the claim; the critic below decides whether it holds
    checks = criticise(card, value, trace["steps"], classes[cls]["methods"])
    # what the run showed outranks what the model said about which end is the front
    if card["field"] in value["attrs"] and card["behaviour"] in ("lifo", "fifo"):
        p = profile(history(trace["steps"], cls, card["field"], classes[cls]["methods"]))
        if p["removes_front"] and not p["removes_end"]:
            card["front"] = "start"
        elif p["removes_end"] and not p["removes_front"]:
            card["front"] = "end"
    confirmed = {c["claim"] for c in checks if c["result"] == "confirmed"}
    # a behaviour the run confirmed decides the drawing, whatever view the model picked
    if any("LIFO" in c for c in confirmed):
        card["view"] = "stack"
    elif any("FIFO" in c for c in confirmed):
        card["view"] = "queue"
    elif any("best priority" in c for c in confirmed):
        card["view"] = "heap"
    # what the rules already know about costs corrects the model where it is too generous
    source = classes[cls]["source"]
    if re.search(r"\.pop\(\s*0\s*\)|\.insert\(\s*0\s*,", source):
        card["notes"] = card["notes"][:3] + [
            "Checked by the agent: this class removes or inserts at the front of a Python list (`pop(0)` / "
            "`insert(0, x)`), which moves every other item - O(n) each time, not O(1). A `collections.deque` "
            "does it in O(1)."]
        card["complexity"] = "Adding at the end is O(1); removing from the front of a list is O(n) as written."
    # prose that asserts an ordering the run did not confirm is dropped rather than passed on
    sorted_seen = any("sorted" in claim for claim in confirmed)
    heap_seen = any("best priority" in claim for claim in confirmed)

    def supported(line: str) -> bool:
        if re.search(r"\bsorted\b", line, re.I) and not sorted_seen:
            return False
        return heap_seen or not re.search(r"heap order|min-heap|max-heap", line, re.I)

    card["how"] = [line for line in card["how"] if supported(line)]
    card["notes"] = [line for line in card["notes"] if supported(line)]
    contradicted = [c for c in checks if c["result"] == "contradicted"]
    proposal = {"ok": True, "structure": True, "id": uuid.uuid4().hex[:12], "teacher": label,
                "cls": cls, "variable": target["variable"], "card": card, "checks": checks,
                "savable": not contradicted and bool(card["idea"]) and bool(card["how"]),
                "signature": signature(cls, classes[cls]["methods"], value)}
    proposal["message"] = (
        "The run contradicts part of this answer, so I will not add it to what I know." if contradicted else
        "Everything that could be checked against the run agrees with this answer.")
    PENDING[proposal["id"]] = proposal
    while len(PENDING) > 40:
        PENDING.pop(next(iter(PENDING)))
    return proposal


def save(proposal_id: str) -> dict:
    """The learner accepted a proposal: it becomes a card the rule-based agent uses from now on."""
    proposal = PENDING.get(proposal_id)
    if proposal is None:
        return {"ok": False, "message": "That suggestion is no longer available - ask again."}
    if not proposal["savable"]:
        return {"ok": False, "message": "A suggestion that the run contradicts cannot be saved."}
    items = [c for c in cards() if c.get("signature", {}).get("cls", "").lower() != proposal["cls"].lower()]
    card = {"id": "learned-" + proposal["id"], **proposal["card"], "signature": proposal["signature"],
            "taught_by": proposal["teacher"], "learned_at": time.strftime("%Y-%m-%d %H:%M"),
            "checks": proposal["checks"]}
    items.append(card)
    _write(items)
    PENDING.pop(proposal_id, None)
    return {"ok": True, "card": card}


def _all_variables(trace: dict) -> dict:
    """Module-level variables at the end of the run, then anything else that was seen along the way."""
    seen: dict = {}
    for step in trace.get("steps", []):
        for frame in step.get("stack", []):
            seen.update(frame.get("locals", {}))
    final = trace.get("final_vars") or {}
    return {**final, **{k: v for k, v in seen.items() if k not in final}}
