"""Recognise linked lists and trees in traced values, whatever the classes are called.

A node is recognised by its shape: an object (or a dictionary used as a record)
that points at other objects of the same class. Attribute names only settle
what the shape cannot: an empty child, and which of two children is the left one.
The interface draws these structures (frontend/src/components/structures.js
applies the same rules); this module describes them in words for the study
sheet and for the agent's explanations.
"""
from __future__ import annotations

import re

LINK = re.compile(r"^(next|nxt|next_?node|link|succ|successor|rest|following)$", re.I)
BACK = re.compile(r"^(prev|previous|prv|prev_?node|back|parent|par|up|pred|predecessor)$", re.I)
LEFT = re.compile(r"^(left|l|lc|lt|lft|l_?child|left_?(child|node|tree)|llink|smaller)$", re.I)
RIGHT = re.compile(r"^(right|r|rc|rt|rgt|r_?child|right_?(child|node|tree)|rlink|larger)$", re.I)
KIDS = re.compile(r"^(children|childs|kids|child_?nodes|subtrees|branches|sons)$", re.I)
PAYLOAD = re.compile(r"^(val|value|data|key|item|info|name|label|char|ch|id|elem|element|num|number|text|word)$", re.I)
MAX_NODES = 120


def _strip(text: str) -> str:
    return text[1:-1] if len(text) >= 2 and text[0] in "'\"" and text[-1] == text[0] else text


def _is_none(value: dict | None) -> bool:
    return bool(value) and value.get("t") == "NoneType"


def _link_name(name: str) -> bool:
    return bool(LINK.match(name) or LEFT.match(name) or RIGHT.match(name))


def record(value: dict | None) -> tuple[str, list[tuple[str, dict]]] | None:
    """An object, or a dictionary used as a record, as (class, fields)."""
    if not value:
        return None
    if "attrs" in value:
        return value.get("cls", "object"), list(value["attrs"].items())
    entries = value.get("entries")
    if entries and len(entries) <= 8 and all(k.get("t") == "str" for k, _ in entries):
        fields = [(_strip(k["r"]), v) for k, v in entries]
        if any(_link_name(name) or KIDS.match(name) for name, _ in fields):
            return "dict", fields
    return None


def _same_kind(value: dict | None, cls: str) -> bool:
    if not value:
        return False
    if cls == "dict":
        return "entries" in value or (value.get("t") == "dict" and bool(value.get("ref")))
    return value.get("t") == "object" and value.get("cls") == cls


def shape_of(value: dict | None) -> dict | None:
    """{'kind': 'linked', 'link', 'back'} | {'kind': 'binary', 'left', 'right'} | {'kind': 'tree', 'kids'}."""
    rec = record(value)
    if rec is None:
        return None
    cls, fields = rec
    for name, v in fields:
        if "items" in v and v.get("t") not in ("set", "frozenset"):
            if all(_same_kind(x, cls) for x in v["items"]) if v["items"] else KIDS.match(name):
                return {"kind": "tree", "kids": name, "cls": cls}
        elif "entries" in v and cls != "dict":
            if all(_same_kind(x, cls) for _, x in v["entries"]) if v["entries"] else KIDS.match(name):
                return {"kind": "tree", "kids": name, "cls": cls}
    pointers = [(name, v) for name, v in fields
                if _same_kind(v, cls) or (_is_none(v) and (_link_name(name) or BACK.match(name)))]
    forward = [(n, v) for n, v in pointers if not BACK.match(n) and not (v.get("ref") and not v.get("cut"))]
    if not forward:
        forward = [(n, v) for n, v in pointers if not BACK.match(n)]
    names = [n for n, _ in forward]
    back = next((n for n, _ in pointers if n not in names), None)
    if len(names) >= 2:
        left = next((n for n in names if LEFT.match(n)), None) or next((n for n in names if not RIGHT.match(n)), names[0])
        right = next((n for n in names if n != left and RIGHT.match(n)), None) or next(n for n in names if n != left)
        return {"kind": "binary", "left": left, "right": right, "cls": cls}
    if len(names) == 1:
        only = names[0]
        if LEFT.match(only) or RIGHT.match(only):
            # a tree node seen before its other child exists (or while it is being built)
            return {"kind": "binary", "left": only if LEFT.match(only) else "", "right": only if RIGHT.match(only) else "",
                    "cls": cls}
        return {"kind": "linked", "link": only, "back": back, "cls": cls}
    return None


def _field(value: dict, name: str) -> dict | None:
    if not name:
        return None
    if "attrs" in value:
        return value["attrs"].get(name)
    return next((v for k, v in value.get("entries", []) if _strip(k["r"]) == name), None)


def payload(value: dict, skip: tuple[str, ...]) -> str:
    """What a node holds, as short text."""
    rec = record(value)
    if rec is None:
        return value.get("r", "")
    cls, fields = rec
    data = [(n, v) for n, v in fields if n not in skip and not BACK.match(n)
            and not (v.get("t") == "object" and v.get("cls") == cls) and v.get("t") != "function"]
    if len(data) == 1:
        return _strip(data[0][1]["r"])
    known = next((v for n, v in data if PAYLOAD.match(n)), None)
    if known is not None:
        return _strip(known["r"])
    return " ".join(f"{n}={_strip(v['r'])}" for n, v in data[:3]) or cls


def chain_of(value: dict, shape: dict, limit: int = 60) -> tuple[list[str], str]:
    """Labels of a linked list in order, and how it ends: 'none', 'cycle' or 'more'."""
    labels: list[str] = []
    node, end = value, "none"
    while node and record(node):
        if len(labels) >= limit:
            end = "more"
            break
        labels.append(payload(node, (shape["link"],)))
        nxt = _field(node, shape["link"])
        if nxt and nxt.get("ref"):
            end = "more" if nxt.get("cut") else "cycle"
            break
        node = nxt
    return labels, end


def tree_of(value: dict | None, shape: dict, budget: list[int] | None = None) -> dict | None:
    """{'label', 'children': [...]}; a binary node always has two entries, None for a missing child."""
    budget = budget if budget is not None else [MAX_NODES]
    if not value or _is_none(value) or value.get("ref") or record(value) is None:
        return None
    budget[0] -= 1
    if shape["kind"] == "binary":
        node = {"label": payload(value, (shape["left"], shape["right"])), "children": [None, None]}
        if budget[0] > 0:
            node["children"] = [tree_of(_field(value, shape["left"]), shape, budget),
                                tree_of(_field(value, shape["right"]), shape, budget)]
        return node
    kids = _field(value, shape["kids"]) or {}
    children = kids.get("items") or [v for _, v in kids.get("entries", [])]
    return {"label": payload(value, (shape["kids"],)),
            "children": [tree_of(k, shape, budget) for k in children[:12]] if budget[0] > 0 else []}


def _measure(tree: dict | None, depth: int = 1) -> tuple[int, int, int]:
    """(nodes, height, leaves)"""
    if tree is None:
        return 0, 0, 0
    kids = [k for k in tree["children"] if k]
    if not kids:
        return 1, depth, 1
    parts = [_measure(k, depth + 1) for k in kids]
    return 1 + sum(p[0] for p in parts), max(p[1] for p in parts), sum(p[2] for p in parts)


def _inorder(tree: dict | None, out: list[str]) -> list[str]:
    if tree is not None:
        _inorder(tree["children"][0], out)
        out.append(tree["label"])
        _inorder(tree["children"][1], out)
    return out


def _levels(tree: dict) -> list[list[str]]:
    rows, row = [], [tree]
    while row:
        rows.append([n["label"] for n in row])
        row = [k for n in row for k in n["children"] if k]
    return rows


def _as_number(text: str) -> float | None:
    try:
        return float(text)
    except ValueError:
        return None


def _listing(labels: list[str], limit: int = 14) -> str:
    shown = ", ".join(labels[:limit])
    return shown + (f", … ({len(labels)} in all)" if len(labels) > limit else "")


def graph_of(value: dict | None) -> tuple[list[str], list[tuple[str, str, str | None]]] | None:
    """(nodes, edges) when a dictionary stores a graph: each key with the nodes it connects to.

    Accepts lists, sets or tuples of neighbours, (neighbour, cost) pairs, and nested dictionaries.
    """
    entries = (value or {}).get("entries")
    if not entries or not 1 <= len(entries) <= 24 or any("items" in k or "entries" in k for k, _ in entries):
        return None
    keys = [k["r"] for k, _ in entries]
    edges: list[tuple[str, str, str | None]] = []
    for k, v in entries:
        if "entries" in v:
            edges += [(k["r"], to["r"], w["r"]) for to, w in v["entries"]]
        elif "items" in v:
            for item in v["items"]:
                pair = item.get("items")
                if pair is not None and len(pair) == 2 and "items" not in pair[0]:
                    edges.append((k["r"], pair[0]["r"], pair[1]["r"]))
                elif pair is None and "entries" not in item and "attrs" not in item:
                    edges.append((k["r"], item["r"], None))
                else:
                    return None
        else:
            return None
    targets = {to for _, to, _ in edges}
    # neighbours must be nodes of the same graph: at least one of them is itself a key
    if not edges or not targets & set(keys) or len(set(keys) | targets) > 24:
        return None
    return list(dict.fromkeys(keys + sorted(targets - set(keys)))), edges


def grid_of(value: dict | None) -> tuple[int, int] | None:
    """(rows, columns) of a list of equally long lists of plain values."""
    rows = (value or {}).get("items")
    if not rows or len(rows) < 2 or value.get("t") not in ("list", "tuple"):
        return None
    if not all("items" in row and row.get("t") in ("list", "tuple") for row in rows):
        return None
    width = len(rows[0]["items"])
    plain = all(len(row["items"]) == width and all("items" not in c and "entries" not in c and "attrs" not in c
                                                   for c in row["items"]) for row in rows)
    return (len(rows), width) if plain and width >= 2 else None


def _web(value: dict) -> tuple[int, int] | None:
    """(objects, references) when objects of one class point at each other in loops or share nodes."""
    cls = value.get("cls")
    if "attrs" not in value or cls is None:
        return None
    seen: set = set()
    links = 0
    tangled = False
    stack = [value]
    while stack and len(seen) < 200:
        node = stack.pop()
        if node.get("id") in seen:
            tangled = True
            continue
        seen.add(node.get("id"))
        for attr in node.get("attrs", {}).values():
            for other in [attr] + list(attr.get("items", [])) + [v for _, v in attr.get("entries", [])]:
                if other.get("t") == "object" and other.get("cls") == cls:
                    links += 1
                    if other.get("ref") and not other.get("cut"):
                        tangled = True
                    elif "attrs" in other:
                        stack.append(other)
    return (len(seen), links) if tangled and len(seen) >= 2 else None


def summarise(value: dict | None) -> dict | None:
    """Plain-language facts about a linked list, tree, graph or grid; None for any other value."""
    graph = graph_of(value)
    if graph:
        nodes, edges = graph
        pairs = {(a, b) for a, b, _ in edges}
        both_ways = all((b, a) in pairs for a, b in pairs)
        weighted = any(w is not None for _, _, w in edges)
        count = len(pairs) // 2 if both_ways else len(pairs)
        kind = ("weighted " if weighted else "") + "graph"
        facts = [f"{len(nodes)} node(s) and {count} edge(s), stored as an adjacency list: each node with the "
                 f"nodes it connects to" + (" and the cost of each edge" if weighted else "") + ".",
                 ("Every edge is stored in both directions, so the graph is undirected." if both_ways
                  else "Edges are stored in one direction only, so the graph is directed.")]
        busiest = max(nodes, key=lambda n: sum(1 for a, _, _ in edges if a == n))
        facts.append(f"Neighbours of {_strip(busiest)}: "
                     + ", ".join(_strip(b) + (f" (cost {w})" if w is not None else "") for a, b, w in edges if a == busiest))
        return {"kind": kind, "nodes": len(nodes), "height": None,
                "text": f"{kind} with {len(nodes)} node(s) and {count} edge(s)", "facts": facts}
    grid = grid_of(value)
    if grid:
        return {"kind": "grid", "nodes": grid[0] * grid[1], "height": None,
                "text": f"grid of {grid[0]} rows × {grid[1]} columns",
                "facts": [f"{grid[0]} row(s) × {grid[1]} column(s): a list of lists. `name[r][c]` is the item in "
                          f"row r, column c, both counted from 0."]}
    web = _web(value) if value and shape_of(value) and shape_of(value)["kind"] != "linked" else None
    if web:
        return {"kind": "graph of objects", "nodes": web[0], "height": None,
                "text": f"{web[0]} `{value['cls']}` objects connected by {web[1]} reference(s)",
                "facts": [f"{web[0]} `{value['cls']}` object(s) that point at each other through {web[1]} "
                          f"reference(s). Some object is reached by more than one route, so this is a graph, "
                          f"not a tree."]}
    shape = shape_of(value)
    if shape is None:
        return None
    if shape["kind"] == "linked":
        labels, end = chain_of(value, shape)
        kind = ("circular " if end == "cycle" else "") + ("doubly " if shape["back"] else "") + "linked list"
        arrow = " ⇄ " if shape["back"] else " → "
        tail = {"none": "None", "cycle": "(back to the start)", "more": "…"}[end]
        text = arrow.join(labels[:14] + ([f"… {len(labels) - 14} more"] if len(labels) > 14 else []) + [tail])
        facts = [f"{len(labels)}{'+' if end == 'more' else ''} node(s), linked through `.{shape['link']}`"
                 + (f" and back through `.{shape['back']}`" if shape["back"] else "") + ".",
                 f"From the head: {text}"]
        return {"kind": kind, "nodes": len(labels), "height": None, "text": text, "facts": facts}
    tree = tree_of(value, shape)
    nodes, height, leaves = _measure(tree)
    rows = _levels(tree)
    facts = [f"{nodes} node(s), height {height} (levels from the root to the deepest node), {leaves} leaf node(s).",
             "Level by level: " + "  |  ".join(", ".join(row) for row in rows[:6]) + ("  | …" if len(rows) > 6 else "")]
    kind = "binary tree" if shape["kind"] == "binary" else "tree"
    if shape["kind"] == "binary":
        order = _inorder(tree, [])
        facts.append(f"In-order (left, node, right): {_listing(order)}")
        numbers = [_as_number(x) for x in order]
        ordered = order if None in numbers else numbers
        if nodes >= 3 and all(a < b for a, b in zip(ordered, ordered[1:])):
            kind = "binary search tree"
            facts.append("The in-order sequence is sorted, so every node is larger than everything in its left "
                         "subtree and smaller than everything in its right subtree: a binary search tree.")
        facts[0] = facts[0][:-1] + f"; children are `.{shape['left']}` and `.{shape['right']}`."
    else:
        facts[0] = facts[0][:-1] + f"; children are kept in `.{shape['kids']}`."
    return {"kind": kind, "nodes": nodes, "height": height, "text": f"{kind} with {nodes} node(s), height {height}",
            "facts": facts}


def find(variables: dict, limit: int = 4) -> list[dict]:
    """Linked lists and trees among these variables, looking one attribute deep (`bst.root`, `ll.head`)."""
    found: list[dict] = []
    seen: set = set()
    for name, value in variables.items():
        if value.get("t") in ("function", "class", "module") or value.get("ref"):
            continue
        hits = [(name, value)]
        if "attrs" in value and shape_of(value) is None:
            hits = [(f"{name}.{attr}", v) for attr, v in value["attrs"].items()]
        for path, candidate in hits:
            summary = summarise(candidate)
            if summary is None or candidate.get("id") in seen or summary["nodes"] < 1:
                continue
            seen.add(candidate.get("id"))
            holder = value.get("cls") if path != name else None
            found.append({"name": path, "variable": name, "holder": holder, "value": value, **summary})
    # the biggest structures are the interesting ones; a cursor into a list is not a second list
    found.sort(key=lambda s: -s["nodes"])
    kept: list[dict] = []
    for item in found:
        if len(kept) < limit and not any(item["variable"] == other["variable"]
                                         or _inside(item["value"], other["value"]) for other in kept):
            kept.append(item)
    return kept


def kind_of(value: dict | None) -> tuple[str, str | None] | None:
    """(kind, attribute) when the value is a linked list / tree, or an object that holds one."""
    summary = summarise(value)
    if summary:
        return summary["kind"], None
    for attr, inner in (value or {}).get("attrs", {}).items():
        summary = summarise(inner)
        if summary:
            return summary["kind"], attr
    return None


def _inside(value: dict, other: dict) -> bool:
    """Is `value` one of the nodes already shown as part of `other`?"""
    target = value.get("id")
    if target is None or value is other:
        return False
    stack, steps = [other], 0
    while stack and steps < 600:
        node = stack.pop()
        steps += 1
        if node.get("id") == target:
            return True
        stack.extend(node.get("attrs", {}).values())
        stack.extend(node.get("items", []))
        stack.extend(v for _, v in node.get("entries", []))
    return False
