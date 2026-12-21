"""Java tracing: the raw result of trace_java and what build_trace makes of it."""
import copy
import os
import shutil
import subprocess
import time

import pytest

from app.execution import java_trace
from app.execution.java_trace import trace_java
from app.execution.trace import build_trace, variable_history

pytestmark = pytest.mark.skipif(shutil.which("javac") is None or shutil.which("java") is None,
                                reason="needs a JDK on the PATH")

RAW_KEYS = {"status", "events", "final", "stdout", "output_truncated", "error", "inputs_used",
            "inputs_given", "input_spans", "waiting", "duration_ms"}
_cache: dict = {}


def java(*lines: str) -> str:
    return "\n".join(lines) + "\n"


def trace(code: str, stdin: str = "", **options) -> dict:
    """trace_java, run once per distinct program (several tests look at the same run)."""
    key = (code, stdin, tuple(sorted(options.items())))
    if key not in _cache:
        _cache[key] = trace_java(code, stdin, **options)
    return copy.deepcopy(_cache[key])


def of_kind(raw: dict, kind: str, func: str | None = None) -> list[dict]:
    return [e for e in raw["events"] if e["ev"] == kind and (func is None or e["func"] == func)]


def frame(event: dict, func: str) -> dict:
    return next(f for f in reversed(event["frames"]) if f["func"] == func)


def value(event: dict, name: str, func: str = "main") -> dict:
    return frame(event, func)["locals"][name]


def text(event: dict, name: str, func: str = "main") -> str | None:
    return frame(event, func)["locals"].get(name, {}).get("r")


def all_values(raw: dict):
    """Every serialised value of a result, however deeply nested."""
    def walk(v):
        yield v
        for item in v.get("items", []):
            yield from walk(item)
        for key, val in v.get("entries", []):
            yield from walk(key)
            yield from walk(val)
        for val in v.get("attrs", {}).values():
            yield from walk(val)

    snapshots = list(raw["events"]) + ([raw["final"]] if raw["final"] else [])
    for snap in snapshots:
        for fr in snap["frames"]:
            for v in fr.get("locals", {}).values():
                yield from walk(v)
        if "ret" in snap:
            yield from walk(snap["ret"])


# ------------------------------------------------------------------ a counting loop
LOOP = java(
    "public class Main {",                                   # 1
    "    public static void main(String[] args) {",          # 2
    "        int total = 0;",                                # 3
    "        for (int i = 1; i <= 3; i++) {",                # 4
    "            total += i;",                               # 5
    "            System.out.println(\"i=\" + i);",           # 6
    "        }",                                             # 7
    "        System.out.print(\"total: \");",                # 8
    "        System.out.println(total);",                    # 9
    "    }",                                                 # 10
    "}",
)


def test_counting_loop_lines_values_and_output():
    raw = trace(LOOP)
    assert RAW_KEYS <= set(raw)
    assert raw["status"] == "ok" and raw["error"] is None and raw["waiting"] is None
    assert raw["stdout"] == "i=1\ni=2\ni=3\ntotal: 6\n"
    assert raw["output_truncated"] is False and raw["input_spans"] == []

    lines = of_kind(raw, "line", "main")
    assert [e["line"] for e in lines] == [3, 4, 5, 6, 4, 5, 6, 4, 5, 6, 4, 8, 9, 10]
    # "line" means the line is about to run: on line 5 the old total is still there
    at5 = [e for e in lines if e["line"] == 5]
    assert [(text(e, "i"), text(e, "total")) for e in at5] == [("1", "0"), ("2", "1"), ("3", "3")]
    at6 = [e for e in lines if e["line"] == 6]
    assert [text(e, "total") for e in at6] == ["1", "3", "6"]
    assert value(at5[0], "total") == {"t": "int", "r": "0"}
    assert "total" not in frame(lines[0], "main")["locals"]      # not declared yet on line 3
    assert "i" not in frame(lines[-1], "main")["locals"]         # out of scope after the loop

    # the output only grows at the steps that print (lines 6, 8 and 9), print() without a newline included
    assert [e["out"] for e in lines] == [0, 0, 0, 0, 4, 4, 4, 8, 8, 8, 12, 12, 19, 21]
    assert all(e["inp"] == 0 for e in raw["events"])


def test_every_snapshot_starts_with_the_module_frame_and_main_is_next():
    raw = trace(LOOP)
    first = raw["events"][0]   # the program starts: "<module>" on the line that declares main
    assert (first["ev"], first["fid"], first["func"], first["line"]) == ("line", 0, "<module>", 2)
    assert first["frames"] == [{"id": 0, "func": "<module>", "line": 2, "locals": {}}]
    call = raw["events"][1]
    assert (call["ev"], call["func"], call["line"]) == ("call", "main", 2)
    for event in raw["events"]:
        assert event["frames"][0]["id"] == 0 and event["frames"][0]["func"] == "<module>"
        assert {"ev", "line", "fid", "func", "frames", "out", "inp"} <= set(event)
    for event in raw["events"][1:]:
        assert [f["func"] for f in event["frames"]] == ["<module>", "main"]
        assert event["frames"][1]["id"] == event["fid"] == 1
    last = raw["events"][-1]
    assert (last["ev"], last["line"], last["ret"]) == ("return", 10, {"t": "void", "r": "void"})
    assert raw["final"] == {"frames": [{"id": 0, "func": "<module>", "line": 2, "locals": {}}],
                            "out": 21, "inp": 0}


# ------------------------------------------------------------------ calls
CALL = java(
    "public class Calc {",                                   # 1  (any class name works)
    "    static int count = 0;",                             # 2
    "",
    "    static int add(int a, int b) {",                    # 4
    "        int sum = a + b;",                              # 5
    "        count++;",                                      # 6
    "        return sum;",                                   # 7
    "    }",
    "",
    "    public static void main(String[] args) {",          # 10
    "        int x = add(2, 3);",                            # 11
    "        System.out.println(x);",                        # 12
    "    }",                                                 # 13
    "}",
)


def test_static_method_call_and_return():
    raw = trace(CALL)
    assert raw["status"] == "ok" and raw["stdout"] == "5\n"
    kinds = [(e["ev"], e["func"], e["line"]) for e in raw["events"]]
    assert kinds == [
        ("line", "<module>", 10),
        ("call", "<clinit>", 2), ("line", "<clinit>", 2), ("return", "<clinit>", 2),   # static int count = 0;
        ("call", "main", 10), ("line", "main", 11),
        ("call", "add", 4), ("line", "add", 5), ("line", "add", 6), ("line", "add", 7), ("return", "add", 7),
        ("line", "main", 12), ("line", "main", 13), ("return", "main", 13),
    ]
    call = of_kind(raw, "call", "add")[0]
    assert [f["func"] for f in call["frames"]] == ["<module>", "main", "add"]      # depth 2
    assert frame(call, "add")["locals"] == {"a": {"t": "int", "r": "2"}, "b": {"t": "int", "r": "3"}}
    assert frame(call, "main")["line"] == 11
    ret = of_kind(raw, "return", "add")[0]
    assert ret["ret"] == {"t": "int", "r": "5"}
    assert ret["frames"][-1]["id"] == ret["fid"] == call["fid"]                    # still on the stack
    assert text(ret, "sum", "add") == "5"
    after = of_kind(raw, "line", "main")[1]
    assert text(after, "x") == "5" and len(after["frames"]) == 2
    # the static field lives in the module frame and is seen changing
    assert [e["frames"][0]["locals"]["count"]["r"] for e in of_kind(raw, "line", "add")] == ["0", "0", "1"]
    assert raw["final"]["frames"][0]["locals"] == {"count": {"t": "int", "r": "1"}}
    ids = [e["fid"] for e in of_kind(raw, "call")]
    assert len(set(ids)) == len(ids) and 0 not in ids
    assert of_kind(raw, "call", "main")[0]["fid"] == 1     # main is frame 1 even after a static initialiser


FACT = java(
    "public class Main {",                                   # 1
    "    static int fact(int n) {",                          # 2
    "        if (n <= 1) {",                                 # 3
    "            return 1;",                                 # 4
    "        }",
    "        return n * fact(n - 1);",                       # 6
    "    }",
    "",
    "    public static void main(String[] args) {",          # 9
    "        System.out.println(fact(4));",                  # 10
    "    }",
    "}",
)


def test_recursion_builds_and_unwinds_the_stack():
    raw = trace(FACT)
    assert raw["status"] == "ok" and raw["stdout"] == "24\n"
    calls = of_kind(raw, "call", "fact")
    assert [text(e, "n", "fact") for e in calls] == ["4", "3", "2", "1"]
    assert [len(e["frames"]) for e in calls] == [3, 4, 5, 6]
    deepest = calls[-1]
    assert [f["locals"]["n"]["r"] for f in deepest["frames"][2:]] == ["4", "3", "2", "1"]
    assert len({f["id"] for f in deepest["frames"]}) == 6
    returns = of_kind(raw, "return", "fact")
    assert [e["ret"]["r"] for e in returns] == ["1", "2", "6", "24"]
    assert [e["line"] for e in returns] == [4, 6, 6, 6]
    assert [e["fid"] for e in returns] == [e["fid"] for e in reversed(calls)]

    steps = build_trace(raw, FACT)
    assert steps["stats"]["max_depth"] == 5      # <module> > main > fact x 4
    assert [s["ret"]["r"] for s in steps["steps"] if s["event"] == "return" and s["func"] == "fact"] == \
        ["1", "2", "6", "24"]


# ------------------------------------------------------------------ values
DATA = java(
    "import java.util.*;",                                               # 1
    "",
    "public class Main {",
    "    public static void main(String[] args) {",                      # 4
    "        int[] nums = {5, 3, 8};",                                   # 5
    "        nums[1] = 42;",                                             # 6
    "        int[][] grid = new int[2][2];",                             # 7
    "        grid[1][0] = 7;",                                           # 8
    "        ArrayList<Integer> list = new ArrayList<>();",              # 9
    "        list.add(10);",                                             # 10
    "        list.add(20);",                                             # 11
    "        list.remove(0);",                                           # 12
    "        Map<String, Integer> ages = new HashMap<>();",              # 13
    "        ages.put(\"ann\", 30);",                                    # 14
    "        Set<Integer> seen = new TreeSet<>(List.of(3, 1, 2));",      # 15
    "        Deque<String> stack = new ArrayDeque<>();",                 # 16
    "        stack.push(\"a\");",                                        # 17
    "        LinkedList<Integer> queue = new LinkedList<>(list);",       # 18
    "        String word = \"it's\";",                                   # 19
    "        String none = null;",                                       # 20
    "        double half = 2.5;",                                        # 21
    "        char letter = 'x';",                                        # 22
    "        boolean ok = true;",                                        # 23
    "        long big = 1L << 40;",                                      # 24
    "        Integer boxed = 7;",                                        # 25
    "        StringBuilder sb = new StringBuilder(\"ab\");",             # 26
    "        Scanner in = new Scanner(System.in);",                      # 27
    "        int[] many = new int[100];",                                # 28
    "        System.out.println(nums[1]);",                              # 29
    "    }",
    "}",
)


def at_line(raw: dict, line: int, func: str = "main") -> dict:
    return next(e for e in of_kind(raw, "line", func) if e["line"] == line)


def test_int_array_being_modified():
    raw = trace(DATA)
    assert raw["status"] == "ok" and raw["stdout"] == "42\n"
    before, after = value(at_line(raw, 6), "nums"), value(at_line(raw, 7), "nums")
    assert before == {"t": "list", "id": before["id"], "len": 3, "r": "[5, 3, 8]",
                      "items": [{"t": "int", "r": "5"}, {"t": "int", "r": "3"}, {"t": "int", "r": "8"}]}
    assert after["r"] == "[5, 42, 8]" and after["id"] == before["id"]          # same array, new content
    assert text(at_line(raw, 8), "grid") == "[[0, 0], [0, 0]]"
    grid = value(at_line(raw, 9), "grid")
    assert grid["r"] == "[[0, 0], [7, 0]]" and [row["t"] for row in grid["items"]] == ["list", "list"]
    assert grid["items"][0]["id"] != grid["items"][1]["id"] != grid["id"]
    many = value(at_line(raw, 29), "many")
    assert many["len"] == 100 and len(many["items"]) == 60 and many["r"].endswith("…")


def test_collections_strings_and_primitives():
    raw = trace(DATA)
    assert [text(at_line(raw, n), "list") for n in (10, 11, 12, 13)] == ["[]", "[10]", "[10, 20]", "[20]"]
    final = frame(at_line(raw, 29), "main")["locals"]
    assert final["list"] == {"t": "list", "id": final["list"]["id"], "len": 1,
                             "items": [{"t": "int", "r": "20"}], "r": "[20]"}
    assert final["ages"]["t"] == "dict" and final["ages"]["r"] == "{'ann': 30}"
    assert final["ages"]["entries"] == [[{"t": "str", "r": "'ann'", "len": 3}, {"t": "int", "r": "30"}]]
    assert (final["seen"]["t"], final["seen"]["r"], final["seen"]["len"]) == ("set", "{1, 2, 3}", 3)
    assert (final["stack"]["t"], final["stack"]["r"]) == ("list", "['a']")
    assert (final["queue"]["t"], final["queue"]["r"]) == ("list", "[20]")
    assert final["word"] == {"t": "str", "r": "\"it's\"", "len": 4}             # quoted like Python's repr
    assert final["none"] == {"t": "NoneType", "r": "null"}
    assert final["half"] == {"t": "float", "r": "2.5"}
    assert final["letter"] == {"t": "char", "r": "'x'"}
    assert final["ok"] == {"t": "bool", "r": "true"}
    assert final["big"] == {"t": "int", "r": "1099511627776"}
    assert final["boxed"] == {"t": "int", "r": "7"}
    assert final["sb"] == {"t": "StringBuilder", "r": "ab"}                     # other JDK objects: toString()
    assert final["in"]["t"] == "Scanner"
    assert final["args"]["r"] == "[]"
    for v in all_values(raw):
        assert isinstance(v["t"], str) and len(v["r"]) <= 160


NODES = java(
    "public class Main {",                                   # 1
    "    static class Node {",                               # 2
    "        int val;",                                      # 3
    "        Node next;",                                    # 4
    "",
    "        Node(int val) {",                               # 6
    "            this.val = val;",                           # 7
    "        }",                                             # 8
    "    }",
    "",
    "    public static void main(String[] args) {",          # 11
    "        Node head = new Node(1);",                      # 12
    "        head.next = new Node(2);",                      # 13
    "        head.next.next = new Node(3);",                 # 14
    "        Node cur = head.next;",                         # 15
    "        cur.next.next = head;",                         # 16
    "        int n = cur.val;",                              # 17
    "    }",
    "}",
)


def test_linked_list_of_node_objects():
    raw = trace(NODES)
    assert raw["status"] == "ok"
    built = value(at_line(raw, 15), "head")
    assert built["t"] == "object" and built["cls"] == "Node"
    assert built["r"] == "Node(val=1, next=Node(…))"
    second = built["attrs"]["next"]
    third = second["attrs"]["next"]
    assert [n["attrs"]["val"]["r"] for n in (built, second, third)] == ["1", "2", "3"]
    assert third["attrs"]["next"] == {"t": "NoneType", "r": "null"} and third["r"] == "Node(val=3, next=null)"
    assert len({built["id"], second["id"], third["id"]}) == 3

    # the same object keeps its id, whichever variable leads to it and whenever it is looked at
    assert value(at_line(raw, 13), "head")["id"] == value(at_line(raw, 17), "head")["id"] == built["id"]
    assert value(at_line(raw, 16), "cur")["id"] == second["id"]

    # the list is closed into a ring on line 16: the object already on the path is only referred to
    ring = value(at_line(raw, 17), "head")
    back = ring["attrs"]["next"]["attrs"]["next"]["attrs"]["next"]
    assert back == {"t": "object", "cls": "Node", "id": built["id"], "ref": True, "r": "<Node>"}

    # a constructor is a call named after its class, with "this" among its variables
    ctor = of_kind(raw, "call", "Node")[0]
    assert ctor["line"] == 6 and [f["func"] for f in ctor["frames"]] == ["<module>", "main", "Node"]
    assert list(frame(ctor, "Node")["locals"]) == ["this", "val"]
    assert text(ctor, "this", "Node") == "Node(val=0, next=null)" and text(ctor, "val", "Node") == "1"
    done = of_kind(raw, "return", "Node")[0]
    assert text(done, "this", "Node") == "Node(val=1, next=null)" and done["ret"]["t"] == "void"


def test_long_chains_are_cut_off():
    code = java(
        "public class Main {",
        "    static class Node { int val; Node next; Node(int v, Node n) { val = v; next = n; } }",
        "    public static void main(String[] args) {",
        "        Node head = null;",
        "        for (int i = 0; i < 50; i++) head = new Node(i, head);",
        "        int done = 1;",
        "    }",
        "}",
    )
    raw = trace(code)
    node = value(at_line(raw, 6), "head")
    length = 0
    while "attrs" in node:
        length += 1
        node = node["attrs"]["next"]
    assert length == 40 and node["ref"] is True and node["cut"] is True and node["r"] == "<Node>"


# ------------------------------------------------------------------ errors
CRASH = java(
    "public class Main {",                                   # 1
    "    static int pick(int[] data, int index) {",          # 2
    "        return data[index];",                           # 3
    "    }",
    "",
    "    public static void main(String[] args) {",          # 6
    "        int[] data = {1, 2, 3};",                       # 7
    "        System.out.println(\"start\");",                # 8
    "        int value = pick(data, 5);",                    # 9
    "        System.out.println(value);",                    # 10
    "    }",
    "}",
)


def test_uncaught_exception_is_located():
    raw = trace(CRASH)
    assert raw["status"] == "error"
    error = raw["error"]
    assert error["type"] == "ArrayIndexOutOfBoundsException"
    assert error["message"] == "Index 5 out of bounds for length 3"
    assert error["line"] == 3
    assert error["traceback"] == [{"line": 9, "func": "main", "code": "int value = pick(data, 5);"},
                                  {"line": 3, "func": "pick", "code": "return data[index];"}]
    last = raw["events"][-1]
    assert (last["ev"], last["line"], last["func"], last["first"]) == ("exception", 3, "pick", True)
    assert last["exc"] == {"type": "ArrayIndexOutOfBoundsException", "msg": "Index 5 out of bounds for length 3"}
    assert [f["func"] for f in last["frames"]] == ["<module>", "main", "pick"]
    assert raw["stdout"].startswith("start\n") and "ArrayIndexOutOfBoundsException" in raw["stdout"]
    assert raw["final"]["frames"][0]["id"] == 0

    steps = build_trace(raw, CRASH)
    assert steps["status"] == "error" and steps["error"]["line"] == 3
    assert (steps["steps"][-1]["event"], steps["steps"][-1]["line"]) == ("exception", 3)
    assert [f["func"] for f in steps["steps"][-1]["stack"]] == ["<module>", "main", "pick"]


def test_caught_exception_continues_in_the_handler():
    code = java(
        "public class Main {",                                   # 1
        "    static int parse(String s) {",                      # 2
        "        return Integer.parseInt(s);",                   # 3
        "    }",
        "    public static void main(String[] args) {",          # 5
        "        int n;",
        "        try {",                                         # 7
        "            n = parse(\"abc\");",                       # 8
        "        } catch (NumberFormatException e) {",           # 9
        "            n = -1;",                                   # 10
        "        }",
        "        String s = null;",                              # 12
        "        System.out.println(n + s.length());",           # 13
        "    }",
        "}",
    )
    raw = trace(code)
    thrown, fatal = of_kind(raw, "exception")
    assert (thrown["func"], thrown["line"], thrown["exc"]["type"]) == ("parse", 3, "NumberFormatException")
    assert thrown["exc"]["msg"] == 'For input string: "abc"'
    following = raw["events"][raw["events"].index(thrown) + 1]
    assert (following["ev"], following["func"], following["line"]) == ("line", "main", 9)
    assert [f["func"] for f in following["frames"]] == ["<module>", "main"]     # parse was unwound
    assert text(at_line(raw, 12), "n") == "-1"
    assert raw["status"] == "error" and raw["error"]["type"] == "NullPointerException"
    assert raw["error"]["line"] == fatal["line"] == 13 and "\"s\" is null" in raw["error"]["message"]


def test_compile_error_has_diagnostics_and_no_steps():
    code = java(
        "public class Main {",
        "    public static void main(String[] args) {",
        "        int x = 5",                                     # 3: no semicolon
        "        String s = x;",
        "    }",
        "}",
    )
    raw = trace_java(code)
    assert RAW_KEYS <= set(raw)
    assert raw["status"] == "compile_error" and raw["events"] == [] and raw["final"] is None
    assert raw["error"]["type"] == "CompileError" and raw["error"]["line"] == 3
    assert raw["error"]["message"] == "';' expected" and raw["error"]["traceback"] == []
    assert raw["diagnostics"][0] == {"line": 3, "column": 18, "severity": "error", "message": "';' expected"}
    assert build_trace(raw, code)["steps"] == []

    types = trace_java(java("public class Main {", "    public static void main(String[] a) {",
                            "        int n = \"text\";", "        undefined(n);", "    }", "}"))
    assert [(d["line"], d["severity"]) for d in types["diagnostics"]] == [(3, "error"), (4, "error")]
    assert types["error"]["line"] == 3 and "incompatible types" in types["error"]["message"]


def test_infinite_loop_stops_at_the_step_limit():
    code = java(
        "public class Main {",
        "    public static void main(String[] args) {",
        "        int i = 0;",
        "        while (i < 5) {",                               # 4
        "            System.out.println(i);",                    # 5
        "        }",
        "    }",
        "}",
    )
    raw = trace_java(code, max_events=60)
    assert raw["status"] == "step_limit" and len(raw["events"]) == 60 and raw["final"] is None
    assert [e["line"] for e in raw["events"][-4:]] == [5, 4, 5, 4]
    assert raw["stdout"].startswith("0\n0\n0\n")
    steps = build_trace(raw, code)
    assert steps["truncated"] and steps["error"]["type"] == "InfiniteLoop" and steps["error"]["line"] in (4, 5)


# ------------------------------------------------------------------ input
ASK = java(
    "import java.util.Scanner;",                                 # 1
    "",
    "public class Main {",
    "    public static void main(String[] args) {",              # 4
    "        Scanner sc = new Scanner(System.in);",              # 5
    "        System.out.print(\"Enter n: \");",                  # 6
    "        int n = sc.nextInt();",                             # 7
    "        System.out.print(\"Enter name: \");",               # 8
    "        String name = sc.next();",                          # 9
    "        System.out.println(\"Hello \" + name + \", \" + (n * 2));",   # 10
    "    }",
    "}",
)


def test_scanner_reads_the_input_given_up_front():
    raw = trace(ASK, "21\nAda\n")
    assert raw["status"] == "ok"
    assert raw["stdout"] == "Enter n: Enter name: Hello Ada, 42\n"
    assert raw["inputs_used"] == ["21", "Ada"] and raw["inputs_given"] == 2 and raw["input_spans"] == []
    lines = of_kind(raw, "line", "main")
    assert [(e["line"], e["inp"], e["out"]) for e in lines] == \
        [(5, 0, 0), (6, 0, 0), (7, 0, 9), (8, 1, 9), (9, 1, 21), (10, 2, 21), (11, 2, 35)]
    assert text(at_line(raw, 8), "n") == "21" and text(at_line(raw, 10), "name") == "'Ada'"
    assert raw["final"]["inp"] == 2 and raw["waiting"] is None
    # with interactive=True nothing changes as long as the input is sufficient
    assert trace_java(ASK, "21\nAda", interactive=True)["status"] == "ok"


def test_missing_input_stops_the_program_where_it_waits():
    raw = trace(ASK, interactive=True)
    assert raw["status"] == "needs_input" and raw["error"] is None
    assert raw["waiting"] == {"prompt": "Enter n: "} and raw["stdout"] == "Enter n: "
    assert raw["inputs_used"] == [] and raw["inputs_given"] == 0
    assert raw["events"][-1]["line"] == 7                        # the line that reads
    assert [f["func"] for f in raw["final"]["frames"]] == ["<module>", "main"]
    assert raw["final"]["out"] == 9 and raw["final"]["inp"] == 0

    later = trace(ASK, "21", interactive=True)                   # the answer is added, the run repeated
    assert later["status"] == "needs_input" and later["waiting"] == {"prompt": "Enter name: "}
    assert later["inputs_used"] == ["21"] and later["events"][-1]["line"] == 9
    assert later["final"]["frames"][1]["locals"]["n"] == {"t": "int", "r": "21"}
    built = build_trace(later, ASK)
    assert built["status"] == "needs_input" and built["waiting"] == {"prompt": "Enter name: ", "line": 9}
    assert built["steps"][-1]["line"] == 9 and [f["func"] for f in built["steps"][-1]["stack"]] == ["<module>", "main"]


def test_without_interactive_missing_input_is_the_end_of_input():
    raw = trace(ASK, "21")
    assert raw["status"] == "error" and raw["error"]["type"] == "NoSuchElementException"
    assert raw["error"]["line"] == 9 and raw["inputs_used"] == ["21"]

    loop = java(
        "import java.util.Scanner;",
        "public class Main {",
        "    public static void main(String[] args) {",
        "        Scanner sc = new Scanner(System.in);",
        "        int sum = 0;",
        "        while (sc.hasNextInt()) {",
        "            sum += sc.nextInt();",
        "        }",
        "        System.out.println(sum);",
        "    }",
        "}",
    )
    done = trace_java(loop, "1 2\n3\n")
    assert done["status"] == "ok" and done["stdout"] == "6\n" and done["inputs_used"] == ["1 2", "3"]
    assert trace_java(loop, "1 2\n3\n", interactive=True)["status"] == "needs_input"


def test_echo_input_makes_the_output_read_like_a_terminal():
    raw = trace_java(ASK, "21\nAda", echo_input=True)
    assert raw["stdout"] == "Enter n: 21\nEnter name: Ada\nHello Ada, 42\n"
    assert raw["input_spans"] == [[9, 11], [24, 27]]
    assert [raw["stdout"][a:b] for a, b in raw["input_spans"]] == ["21", "Ada"]
    assert raw["final"]["out"] == len(raw["stdout"])


# ------------------------------------------------------------------ the other files of a project
def test_other_project_files_are_compiled_along_but_not_stepped_through():
    code = java(
        "import java.io.File;",                                          # 1
        "import java.util.Scanner;",                                     # 2
        "",
        "class Shop {",                                                  # 4  (no public class)
        "    public static void main(String[] args) throws Exception {", # 5
        "        Item item = new Item(\"pen\", 3);",                     # 6
        "        int total = item.total(2);",                            # 7
        "        Scanner data = new Scanner(new File(\"data.txt\"));",   # 8
        "        int extra = data.nextInt();",                           # 9
        "        System.out.println(total + extra);",                    # 10
        "    }",
        "}",
    )
    item = java(
        "public class Item {",
        "    String name;",
        "    int price;",
        "    Item(String name, int price) {",
        "        this.name = name;",
        "        this.price = price;",
        "    }",
        "    int total(int count) {",
        "        return price * count;",
        "    }",
        "}",
    )
    stale = "class Shop { this is an older copy of the file being traced and must be ignored }"
    project = {"Item.java": item, "data.txt": "100\n", "Shop.java": stale}
    raw = trace_java(code, files=project, filename="Shop.java")
    assert raw["status"] == "ok" and raw["stdout"] == "106\n"
    assert {e["func"] for e in raw["events"]} == {"<module>", "main"}     # Item's methods: no events, no frames
    assert all(len(e["frames"]) <= 2 for e in raw["events"])
    assert [e["line"] for e in of_kind(raw, "line", "main")] == [6, 7, 8, 9, 10, 11]
    assert text(at_line(raw, 7), "item") == "Item(name='pen', price=3)"   # ... but its objects are shown
    assert text(at_line(raw, 8), "total") == "6" and text(at_line(raw, 10), "extra") == "100"
    assert raw["inputs_used"] == [] and all(e["inp"] == 0 for e in raw["events"])   # a file is not the keyboard

    broken = trace_java(code, files={"Item.java": item.replace("price * count", "price * amount")})
    assert broken["status"] == "compile_error" and broken["error"]["line"] is None
    assert broken["error"]["message"].startswith("Item.java:9: cannot find symbol")
    assert trace_java(code)["status"] == "compile_error"                  # without the other file: no Item

    crash = trace_java(code, files={"Item.java": item}, filename="Shop.java")   # no data.txt this time
    assert crash["status"] == "error" and crash["error"]["type"] == "FileNotFoundException"
    assert crash["error"]["line"] == 8 and "Shop.java:8" in crash["stdout"]


def test_can_trace_is_a_cheap_cached_check(monkeypatch, tmp_path):
    assert java_trace.can_trace() is True
    monkeypatch.setattr(java_trace, "_build", lambda *a, **k: pytest.fail("can_trace must not build the tracer"))
    monkeypatch.setattr(java_trace.subprocess, "run", lambda *a, **k: pytest.fail("the answer is cached"))
    begun = time.perf_counter()
    assert all(java_trace.can_trace() for _ in range(50))
    assert time.perf_counter() - begun < 1.0

    monkeypatch.undo()
    java_trace._probed.clear()                    # a fresh server process, tracer never built: java is asked once
    monkeypatch.setattr(java_trace, "_cache_root", lambda key: tmp_path / key)
    monkeypatch.setattr(java_trace, "_build", lambda *a, **k: pytest.fail("can_trace must not build the tracer"))
    begun = time.perf_counter()
    assert java_trace.can_trace() is True
    assert time.perf_counter() - begun < 5.0
    java_trace._probed.clear()
    monkeypatch.setattr(java_trace.shutil, "which", lambda name: None)
    assert java_trace.can_trace() is False
    java_trace._probed.clear()                    # nothing of this test may be remembered


# ------------------------------------------------------------------ limits and clean-up
def _alive(pid: int) -> bool:
    if os.name == "nt":
        listed = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                                capture_output=True, text=True).stdout
        return f'"{pid}"' in listed
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


@pytest.fixture
def started(monkeypatch):
    """Records the tracer process and the process id of the learner's JVM of every run."""
    seen = []
    original = java_trace._stop

    def spy(proc, pid_file):
        target = None
        if os.path.exists(pid_file):
            with open(pid_file, encoding="ascii") as fh:
                target = int(fh.read().strip())
        try:
            original(proc, pid_file)
        finally:
            seen.append((proc, target))

    monkeypatch.setattr(java_trace, "_stop", spy)
    return seen


def _nothing_left(started) -> None:
    assert started
    for proc, target in started:
        assert proc.poll() is not None
        assert target is not None and not _alive(target)


SLEEPER = java(
    "public class Main {",
    "    public static void main(String[] args) throws Exception {",
    "        System.out.println(\"before\");",
    "        Thread.sleep(60000);",
    "        System.out.println(\"after\");",
    "    }",
    "}",
)


def test_deadline_ends_a_program_that_takes_too_long(started):
    begun = time.perf_counter()
    raw = trace_java(SLEEPER, deadline=1.0)
    assert raw["status"] == "timeout" and raw["final"] is None and raw["stdout"] == "before\n"
    assert [e["line"] for e in of_kind(raw, "line", "main")] == [3, 4]
    assert time.perf_counter() - begun < 8
    assert build_trace(raw, SLEEPER)["error"]["type"] == "Timeout"
    _nothing_left(started)


def test_no_java_process_is_left_after_a_stop(started):
    assert trace_java(ASK, interactive=True)["status"] == "needs_input"
    spinning = java("public class Main {", "    public static void main(String[] args) {",
                    "        long x = 0;", "        while (true) {", "            x++;", "        }", "    }", "}")
    assert trace_java(spinning, max_events=20)["status"] == "step_limit"
    assert trace_java(LOOP)["status"] == "ok"
    assert len(started) == 3
    _nothing_left(started)


def test_a_stuck_tracer_is_killed_together_with_the_program(started, monkeypatch):
    monkeypatch.setattr(java_trace, "GRACE", -55.0)      # give up 5 seconds into a 60 second deadline
    raw = trace_java(SLEEPER, deadline=60.0)             # the tracer is still waiting for the program
    assert RAW_KEYS <= set(raw)
    assert raw["status"] == "timeout" and raw["events"] == []
    _nothing_left(started)


def test_output_is_capped():
    code = java(
        "public class Main {",
        "    public static void main(String[] args) {",
        "        StringBuilder sb = new StringBuilder();",
        "        for (int i = 0; i < 9000; i++) sb.append(\"0123456789\");",
        "        System.out.print(sb);",
        "        int after = 1;",
        "    }",
        "}",
    )
    raw = trace_java(code)
    assert raw["status"] == "ok" and raw["output_truncated"] is True
    assert len(raw["stdout"]) == 60000 and at_line(raw, 6)["out"] == 60000


def test_without_a_jdk_the_result_says_unavailable(monkeypatch):
    monkeypatch.setattr(java_trace.shutil, "which", lambda name: None)
    raw = trace_java(LOOP)
    assert RAW_KEYS <= set(raw)
    assert raw["status"] == "unavailable" and raw["events"] == [] and raw["final"] is None
    assert raw["error"]["type"] == "ToolchainMissing"


def test_the_tracer_is_compiled_once_and_reused():
    trace(LOOP)
    tools = java_trace._toolchain()
    compiled = os.path.join(tools["classes"], "JavaTracer.class")
    stamp = os.stat(compiled).st_mtime_ns
    assert tools["classes"].startswith(os.path.join(java_trace.tempfile.gettempdir(), java_trace.CACHE_NAME))
    java_trace._ready.clear()                                # a new server process finds the build on disk
    assert trace_java(LOOP)["status"] == "ok"
    assert java_trace._toolchain() == tools and os.stat(compiled).st_mtime_ns == stamp


def test_a_small_program_is_traced_quickly():
    code = java(
        "public class Main {",
        "    static int square(int v) {",
        "        return v * v;",
        "    }",
        "    public static void main(String[] args) {",
        "        int sum = 0;",
        "        for (int i = 0; i < 6; i++) {",
        "            sum += square(i);",
        "        }",
        "        System.out.println(sum);",
        "    }",
        "}",
    )
    trace(LOOP)                                              # the tracer itself is built by now
    begun = time.perf_counter()
    raw = trace_java(code)
    elapsed = time.perf_counter() - begun
    assert raw["status"] == "ok" and raw["stdout"] == "55\n" and len(raw["events"]) >= 30
    assert elapsed < 5.0, f"{len(raw['events'])} events took {elapsed:.2f}s"
    assert 0 < raw["duration_ms"] <= elapsed * 1000 + 1


# ------------------------------------------------------------------ build_trace
def test_build_trace_gives_sensible_steps():
    built = build_trace(trace(LOOP), LOOP)
    assert built["status"] == "ok" and built["stdout"] == "i=1\ni=2\ni=3\ntotal: 6\n"
    steps = built["steps"]
    assert [(s["event"], s["func"], s["line"]) for s in steps] == [
        ("line", "<module>", 2),                                 # the program starts: main is called
        ("line", "main", 3), ("line", "main", 4),
        ("line", "main", 5), ("line", "main", 6), ("line", "main", 4),
        ("line", "main", 5), ("line", "main", 6), ("line", "main", 4),
        ("line", "main", 5), ("line", "main", 6), ("line", "main", 4),
        ("line", "main", 8), ("line", "main", 9),
        ("return", "main", 10),                                  # the closing brace: main ends
        ("resume", "<module>", 2),
    ]
    assert steps[0]["calls"] == "main" and steps[-2]["ret"] == {"t": "void", "r": "void"}
    assert [s["depth"] for s in steps[:-1]] == [1] * 15 and steps[-1]["depth"] == 0
    assert all([f["func"] for f in s["stack"]] == ["<module>", "main"] for s in steps[:-1])
    assert [f["func"] for f in steps[-1]["stack"]] == ["<module>"]

    def changes(step):
        return [(c["name"], c["kind"], c["before"], c["after"]) for c in step["changes"]]

    assert changes(steps[0]) == [("args", "param", None, "[]")]
    assert changes(steps[1]) == [("total", "new", None, "0")]            # int total = 0;
    assert changes(steps[2]) == [("i", "new", None, "1")]                # for (int i = 1; ...
    assert changes(steps[3]) == [("total", "upd", "0", "1")]             # total += i;
    assert changes(steps[4]) == []                                       # println
    assert changes(steps[5]) == [("i", "upd", "1", "2")]                 # i++
    assert changes(steps[11]) == [("i", "del", "3", None)]               # the loop is over
    assert [s["out"] for s in steps] == [0, 0, 0, 0, 4, 4, 4, 8, 8, 8, 12, 12, 19, 21, 21, 21]
    assert [h["value"] for h in variable_history(built, "total")] == ["0", "1", "3", "6"]
    assert built["stats"]["line_counts"][5] == 3 and built["stats"]["max_depth"] == 1


def test_build_trace_shows_calls_returns_and_the_way_back():
    built = build_trace(trace(CALL), CALL)
    steps = built["steps"]
    shape = [(s["event"], s["func"], s["line"], s.get("calls")) for s in steps]
    assert shape == [
        ("line", "<module>", 10, "<clinit>"),
        ("return", "<clinit>", 2, None),                         # static int count = 0;
        ("resume", "<module>", 10, "main"),
        ("line", "main", 11, "add"),                             # int x = add(2, 3);  -> the call
        ("line", "add", 5, None), ("line", "add", 6, None),
        ("return", "add", 7, None),
        ("resume", "main", 11, None),                            # ... and the assignment
        ("line", "main", 12, None),
        ("return", "main", 13, None),
        ("resume", "<module>", 10, None),
    ]
    calling = steps[3]
    assert calling["depth"] == 2 and [f["func"] for f in calling["stack"]] == ["<module>", "main", "add"]
    assert [(c["name"], c["kind"], c["after"]) for c in calling["changes"]] == [("a", "param", "2"), ("b", "param", "3")]
    assert steps[6]["ret"] == {"t": "int", "r": "5"}
    assert [(c["func"], c["name"], c["kind"], c["after"]) for c in steps[5]["changes"]] == [("<module>", "count", "upd", "1")]
    assert [(c["name"], c["kind"], c["after"]) for c in steps[7]["changes"]] == [("x", "new", "5")]
    assert built["final_vars"] == {"count": {"t": "int", "r": "1"}}
    assert built["error"] is None and built["truncated"] is False
