"""JavaScript tracing: the Node debugger driver must speak the Python tracer's raw format."""
import inspect
import shutil
import time

import pytest

from app.execution import js_trace
from app.execution.js_trace import trace_js
from app.execution.trace import build_trace, variable_history

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")

RAW_KEYS = {"status", "events", "final", "stdout", "output_truncated", "error", "inputs_used",
            "inputs_given", "input_spans", "waiting", "duration_ms"}

COUNTING_LOOP = """let total = 0;
for (let i = 1; i <= 3; i++) {
  total += i;
  console.log(total);
}
console.log('done');
"""

FUNCTION_CALL = """function add(a, b) {
  const sum = a + b;
  return sum;
}
const result = add(2, 3);
console.log(result);
"""

FACTORIAL = """function fact(n) {
  if (n <= 1) return 1;
  return n * fact(n - 1);
}
console.log(fact(4));
"""

LINKED_LIST = """class Node {
  constructor(value) {
    this.value = value;
    this.next = null;
  }
}
const head = new Node(1);
head.next = new Node(2);
head.next.next = new Node(3);
let count = 0;
for (let node = head; node !== null; node = node.next) {
  count++;
}
"""


def build(raw: dict, code: str) -> dict:
    """build_trace, called the way the application calls it for JavaScript."""
    if "language" in inspect.signature(build_trace).parameters:
        return build_trace(raw, code, "javascript")
    return build_trace(raw, code)


def module_vars(event: dict) -> dict:
    """Top-level variables of a snapshot, as {name: text}, without functions and classes."""
    frame = event["frames"][0]
    assert (frame["id"], frame["func"]) == (0, "<module>")
    return {k: v["r"] for k, v in frame["locals"].items() if v["t"] not in ("function", "class")}


def check_shape(raw: dict) -> None:
    assert RAW_KEYS <= set(raw)
    for ev in raw["events"]:
        assert ev["ev"] in ("line", "call", "return", "exception")
        assert {"line", "fid", "func", "frames", "out", "inp"} <= set(ev)
        assert (ev["frames"][0]["id"], ev["frames"][0]["func"]) == (0, "<module>")
        assert ev["frames"][-1]["id"] == ev["fid"] and ev["frames"][-1]["func"] == ev["func"]
        assert len({f["id"] for f in ev["frames"]}) == len(ev["frames"])


def walk(value: dict):
    yield value
    for item in value.get("items", []):
        yield from walk(item)
    for key, val in value.get("entries", []):
        yield from walk(key)
        yield from walk(val)
    for val in value.get("attrs", {}).values():
        yield from walk(val)


# ------------------------------------------------------------------ steps
def test_counting_loop_lines_values_and_output_positions():
    raw = trace_js(COUNTING_LOOP)
    check_shape(raw)
    assert raw["status"] == "ok" and raw["error"] is None
    assert raw["stdout"] == "1\n3\n6\ndone\n"
    events = raw["events"]
    assert {ev["ev"] for ev in events} == {"line"}
    assert [ev["line"] for ev in events] == [1, 2, 3, 4, 2, 3, 4, 2, 3, 4, 2, 6]
    assert {ev["fid"] for ev in events} == {0}

    # an event shows the state just before its line runs
    assert module_vars(events[0]) == {}                      # `let total` has not run yet
    before_add = [module_vars(ev) for ev in events if ev["line"] == 3]
    assert before_add == [{"total": "0", "i": "1"}, {"total": "1", "i": "2"}, {"total": "3", "i": "3"}]
    before_log = [module_vars(ev)["total"] for ev in events if ev["line"] == 4]
    assert before_log == ["1", "3", "6"]
    assert module_vars(events[-1]) == {"total": "6"}         # the loop variable is out of scope

    # output grows only while a console.log line runs
    assert [ev["out"] for ev in events] == [0, 0, 0, 0, 2, 2, 2, 4, 4, 4, 6, 6]
    for prev, nxt in zip(events, events[1:]):
        if nxt["out"] > prev["out"]:
            assert prev["line"] == 4
    assert all(ev["inp"] == 0 for ev in events)
    assert raw["final"]["out"] == len(raw["stdout"]) == 11
    assert module_vars(raw["final"]) == {"total": "6"}


def test_function_call_has_call_and_return_events():
    raw = trace_js(FUNCTION_CALL)
    check_shape(raw)
    assert raw["status"] == "ok" and raw["stdout"] == "5\n"
    events = raw["events"]
    assert [(ev["ev"], ev["line"], ev["func"]) for ev in events] == [
        ("line", 5, "<module>"), ("call", 1, "add"), ("line", 2, "add"), ("line", 3, "add"),
        ("return", 3, "add"), ("line", 6, "<module>")]
    call = events[1]
    assert call["fid"] == 1 and len(call["frames"]) == 2          # depth 2: <module> and add
    assert {k: v["r"] for k, v in call["frames"][1]["locals"].items()} == {"a": "2", "b": "3"}
    assert call["frames"][0]["line"] == 5                          # the caller waits on line 5
    ret = events[4]
    assert ret["ret"] == {"t": "int", "r": "5"}
    assert ret["frames"][1]["locals"]["sum"]["r"] == "5"           # the frame is still on the stack
    assert len(events[5]["frames"]) == 1 and module_vars(events[5]) == {"result": "5"}


def test_recursion_builds_and_unwinds_the_stack():
    raw = trace_js(FACTORIAL)
    check_shape(raw)
    assert raw["status"] == "ok" and raw["stdout"] == "24\n"
    events = raw["events"]
    calls = [ev for ev in events if ev["ev"] == "call"]
    assert [ev["fid"] for ev in calls] == [1, 2, 3, 4]             # one id per activation
    assert [ev["frames"][-1]["locals"]["n"]["r"] for ev in calls] == ["4", "3", "2", "1"]
    assert max(len(ev["frames"]) for ev in events) == 5
    returns = [ev for ev in events if ev["ev"] == "return"]
    assert [ev["ret"]["r"] for ev in returns] == ["1", "2", "6", "24"]
    assert [ev["fid"] for ev in returns] == [4, 3, 2, 1]
    assert [ev["line"] for ev in returns] == [2, 3, 3, 3]
    assert {ev["func"] for ev in events} == {"<module>", "fact"}   # nothing of console.log is traced

    trace = build(raw, FACTORIAL)
    assert trace["stats"]["max_depth"] == 4
    assert [s["ret"]["r"] for s in trace["steps"] if s["event"] == "return"] == ["1", "2", "6", "24"]


# ----------------------------------------------------------------- values
def test_array_being_modified_keeps_its_identity():
    code = "const nums = [3, 1, 2];\nnums.push(4);\nnums[0] = 9;\nnums.sort((a, b) => a - b);\nconst n = nums.length;\n"
    raw = trace_js(code)
    check_shape(raw)
    assert raw["status"] == "ok"
    seen = [ev["frames"][0]["locals"]["nums"] for ev in raw["events"]
            if ev["fid"] == 0 and ev["ev"] == "line" and "nums" in ev["frames"][0]["locals"]]
    assert [v["r"] for v in seen] == ["[3, 1, 2]", "[3, 1, 2, 4]", "[9, 1, 2, 4]", "[1, 2, 4, 9]"]
    assert {v["t"] for v in seen} == {"list"} and len({v["id"] for v in seen}) == 1
    final = raw["final"]["frames"][0]["locals"]["nums"]
    assert final["len"] == 4 and [x["r"] for x in final["items"]] == ["1", "2", "4", "9"]
    assert all(x["t"] == "int" for x in final["items"])

    trace = build(raw, code)
    assert [h["value"] for h in variable_history(trace, "nums")] == [
        "[3, 1, 2]", "[3, 1, 2, 4]", "[9, 1, 2, 4]", "[1, 2, 4, 9]"]


def test_linked_list_of_class_instances_is_followed():
    raw = trace_js(LINKED_LIST)
    check_shape(raw)
    assert raw["status"] == "ok"
    head = raw["final"]["frames"][0]["locals"]["head"]
    assert (head["t"], head["cls"]) == ("object", "Node")
    assert head["r"] == "Node(value=1, next=Node(…))"
    second = head["attrs"]["next"]
    third = second["attrs"]["next"]
    assert [n["attrs"]["value"]["r"] for n in (head, second, third)] == ["1", "2", "3"]
    assert third["attrs"]["next"] == {"t": "NoneType", "r": "null"}
    assert third["r"] == "Node(value=3, next=null)"
    ids = [head["id"], second["id"], third["id"]]
    assert len(set(ids)) == 3

    # the same object keeps its id in every snapshot, under every name
    for ev in raw["events"]:
        local_vars = ev["frames"][0]["locals"]
        if "head" in local_vars:
            assert local_vars["head"]["id"] == ids[0]
    walked = [ev["frames"][0]["locals"]["node"]["id"] for ev in raw["events"]
              if ev["line"] == 12 and "node" in ev["frames"][0]["locals"]]
    assert walked == ids
    # the constructor runs in its own frame, with `this` being filled in
    built = [ev for ev in raw["events"] if ev["ev"] == "return" and ev["func"] == "Node"]
    assert [ev["ret"]["r"] for ev in built] == [
        "Node(value=1, next=null)", "Node(value=2, next=null)", "Node(value=3, next=null)"]
    assert built[0]["frames"][-1]["locals"]["this"]["id"] == ids[0]
    assert raw["final"]["frames"][0]["locals"]["Node"] == {"t": "class", "r": "Node"}


def test_cycles_are_cut_with_a_reference():
    code = ("class Node {\n  constructor(v) { this.v = v; this.next = null; }\n}\n"
            "const a = new Node(1);\nconst b = new Node(2);\na.next = b;\nb.next = a;\nconst loop = [1];\nloop.push(loop);\n")
    raw = trace_js(code)
    assert raw["status"] == "ok"
    top = raw["final"]["frames"][0]["locals"]
    back = top["a"]["attrs"]["next"]["attrs"]["next"]
    assert back == {"t": "object", "cls": "Node", "id": top["a"]["id"], "ref": True, "r": "<Node>"}
    inner = top["loop"]["items"][1]
    assert inner["ref"] is True and inner["id"] == top["loop"]["id"] and "cut" not in inner


def test_plain_object_record_map_and_set():
    code = ("const student = { name: 'Ada', age: 36, tags: ['x', 'y'] };\nstudent.age += 1;\n"
            "const scores = new Map([['math', 90]]);\nconst seen = new Set([1, 2]);\nconst done = true;\n")
    raw = trace_js(code)
    check_shape(raw)
    assert raw["status"] == "ok"
    top = raw["final"]["frames"][0]["locals"]
    student = top["student"]
    assert (student["t"], student["len"]) == ("dict", 3)
    assert student["r"] == "{'name': 'Ada', 'age': 37, 'tags': ['x', 'y']}"
    assert [[k["r"], v["r"]] for k, v in student["entries"]] == [
        ["'name'", "'Ada'"], ["'age'", "37"], ["'tags'", "['x', 'y']"]]
    assert student["entries"][0][0]["t"] == "str" and student["entries"][2][1]["t"] == "list"
    assert (top["scores"]["t"], top["scores"]["len"]) == ("dict", 1)
    assert [[k["r"], v["r"]] for k, v in top["scores"]["entries"]] == [["'math'", "90"]]
    assert (top["seen"]["t"], top["seen"]["r"]) == ("set", "{1, 2}")
    assert [x["r"] for x in top["seen"]["items"]] == ["1", "2"]
    ages = [module_vars(ev).get("student") for ev in raw["events"]]
    assert "{'name': 'Ada', 'age': 36, 'tags': ['x', 'y']}" in ages   # before line 2 ran


def test_scalar_values_and_text_limits():
    code = ("const n = 42;\nconst f = 1.5;\nconst s = \"it's\";\nconst b = true;\nconst nothing = null;\n"
            "let undef;\nconst big = 10n ** 20n;\nfunction fn() {}\nconst arrow = (x) => x;\n"
            "const long = 'x'.repeat(500);\nconst many = Array.from({ length: 200 }, (_, i) => i);\n"
            "const deep = [[[[[1]]]]];\nconst last = 0;\n")
    raw = trace_js(code)
    assert raw["status"] == "ok"
    top = raw["final"]["frames"][0]["locals"]
    assert top["n"] == {"t": "int", "r": "42"}
    assert top["f"] == {"t": "float", "r": "1.5"}
    assert top["s"] == {"t": "str", "r": '"it\'s"', "len": 4}
    assert top["b"] == {"t": "bool", "r": "true"}
    assert top["nothing"] == {"t": "NoneType", "r": "null"}
    assert top["undef"] == {"t": "NoneType", "r": "undefined"}
    assert top["big"] == {"t": "int", "r": "100000000000000000000"}
    assert top["fn"] == {"t": "function", "r": "fn"} and top["arrow"]["t"] == "function"
    assert top["long"]["len"] == 500 and len(top["long"]["r"]) == 160
    assert top["many"]["len"] == 200 and len(top["many"]["items"]) == 60
    level = top["deep"]
    for _ in range(4):
        level = level["items"][0]
    assert level["ref"] is True and level["cut"] is True          # plain nesting stops at depth 4
    for event in raw["events"] + [raw["final"]]:
        for frame in event["frames"]:
            for value in frame["locals"].values():
                assert all(len(v["r"]) <= 160 for v in walk(value))


def test_block_scoped_variables_come_and_go_and_survive_a_return():
    code = ('function greet(name = "World") {\n  const message = "Hello, " + name;\n  return message;\n}\n'
            "var legacy;\nlegacy = greet();\n{\n  let inner = legacy.length;\n  legacy += inner;\n}\nconst end = 1;\n")
    raw = trace_js(code)
    assert raw["status"] == "ok"
    ret = next(ev for ev in raw["events"] if ev["ev"] == "return")
    # V8 hides block variables at a return; the tracer keeps what the `return` statement started with
    assert {k: v["r"] for k, v in ret["frames"][-1]["locals"].items()} == {
        "name": "'World'", "message": "'Hello, World'"}
    by_line = {ev["line"]: module_vars(ev) for ev in raw["events"] if ev["fid"] == 0 and ev["ev"] == "line"}
    assert by_line[6] == {}                                    # a hoisted `var` shows up once it has a value
    assert by_line[8] == {"legacy": "'Hello, World'"}          # `let inner` has not run yet
    assert by_line[9] == {"legacy": "'Hello, World'", "inner": "12"}
    assert by_line[11] == {"legacy": "'Hello, World12'"}       # the block is over, so is `inner`
    assert module_vars(raw["final"]) == {"legacy": "'Hello, World12'", "end": "1"}


# ----------------------------------------------------------------- errors
def test_uncaught_error_is_located():
    code = ("const items = [1, 2];\nfunction pick(list, i) {\n  return list[i].toFixed(1);\n}\n"
            "console.log(pick(items, 0));\nconsole.log(pick(items, 5));\nconsole.log('never');\n")
    raw = trace_js(code)
    check_shape(raw)
    assert raw["status"] == "error"
    assert raw["stdout"] == "1.0\n"
    error = raw["error"]
    assert (error["type"], error["line"]) == ("TypeError", 3)
    assert "undefined" in error["message"]
    assert [(f["line"], f["func"]) for f in error["traceback"]] == [(6, "<module>"), (3, "pick")]
    assert error["traceback"][-1]["code"] == "return list[i].toFixed(1);"
    last = raw["events"][-1]
    assert (last["ev"], last["line"], last["func"], last["first"]) == ("exception", 3, "pick", True)
    assert last["exc"]["type"] == "TypeError"
    assert module_vars(raw["final"]) == {"items": "[1, 2]"}

    trace = build(raw, code)
    assert trace["steps"][-1]["event"] == "exception" and trace["steps"][-1]["line"] == 3
    assert trace["error"]["type"] == "TypeError"


def test_caught_error_continues_in_the_handler():
    code = ("function risky(x) {\n  if (x > 1) throw new RangeError('too big');\n  return x;\n}\n"
            "let seen = null;\ntry {\n  risky(5);\n} catch (err) {\n  seen = err.message;\n}\nconsole.log(seen);\n")
    raw = trace_js(code)
    assert raw["status"] == "ok" and raw["stdout"] == "too big\n"
    thrown = [ev for ev in raw["events"] if ev["ev"] == "exception"]
    assert [(ev["line"], ev["func"], ev["exc"]) for ev in thrown] == [
        (2, "risky", {"type": "RangeError", "msg": "too big"})]
    after = raw["events"][raw["events"].index(thrown[0]) + 1]
    assert (after["ev"], after["line"], after["fid"]) == ("line", 9, 0)
    assert after["frames"][0]["locals"]["err"]["r"] == "RangeError: too big"


def test_syntax_error_is_a_compile_error():
    raw = trace_js("let x = 1;\nlet y = ;\nconsole.log(x);\n")
    assert RAW_KEYS <= set(raw)
    assert raw["status"] == "compile_error"
    assert raw["events"] == [] and raw["final"] is None and raw["stdout"] == ""
    assert (raw["error"]["type"], raw["error"]["line"]) == ("SyntaxError", 2)
    assert raw["error"]["traceback"] == []
    assert raw["diagnostics"] == [{"line": 2, "column": 9, "severity": "error",
                                   "message": raw["error"]["message"]}]
    trace = build(raw, "let x = 1;\nlet y = ;\nconsole.log(x);\n")
    assert trace["steps"] == [] and trace["error"]["type"] == "SyntaxError"


# ----------------------------------------------------------------- limits
def test_infinite_loop_stops_at_the_step_limit():
    code = "let i = 0;\nwhile (true) {\n  i += 1;\n}\n"
    raw = trace_js(code, max_events=200)
    check_shape(raw)
    assert raw["status"] == "step_limit"
    assert len(raw["events"]) == 200 and raw["final"] is None and raw["error"] is None
    assert raw["events"][-1]["line"] in (2, 3)
    trace = build(raw, code)
    assert trace["truncated"] and len(trace["steps"]) == 200
    assert trace["error"]["type"] == "InfiniteLoop"


@pytest.mark.parametrize("code", [
    "const stop = Date.now() + 60000;\nlet spins = 0;\nwhile (Date.now() < stop) { spins++; }\n",     # busy in JavaScript
    "console.log('before');\nconst cell = new Int32Array(new SharedArrayBuffer(4));\n"
    "Atomics.wait(cell, 0, 0, 60000);\nconsole.log('after');\n",                                    # blocked inside one call
])
def test_deadline_ends_the_run_and_the_process(code, monkeypatch):
    started = []
    real_popen = js_trace.subprocess.Popen

    def spy(*args, **kwargs):
        proc = real_popen(*args, **kwargs)
        started.append(proc)
        return proc

    monkeypatch.setattr(js_trace.subprocess, "Popen", spy)
    t0 = time.perf_counter()
    raw = trace_js(code, max_events=10 ** 9, deadline=1.0)
    elapsed = time.perf_counter() - t0
    check_shape(raw)
    assert raw["status"] == "timeout"
    assert 0.9 < elapsed < 5.0
    assert raw["events"] and raw["final"] is None
    assert len(started) == 1 and started[0].poll() is not None    # no Node process is left behind
    trace = build(raw, code)
    assert trace["truncated"] and trace["error"]["type"] == "Timeout"


def test_runaway_recursion_reports_the_stack_overflow():
    code = "function f(n) {\n  return f(n + 1);\n}\nf(0);\n"
    raw = trace_js(code)
    assert raw["status"] == "error"
    assert (raw["error"]["type"], raw["error"]["line"]) == ("RangeError", 2)
    assert raw["events"][-1]["ev"] == "exception" and len(raw["events"]) <= 1500


def test_a_short_program_is_traced_quickly():
    t0 = time.perf_counter()
    raw = trace_js(COUNTING_LOOP)
    assert raw["status"] == "ok" and time.perf_counter() - t0 < 2.0
    assert raw["duration_ms"] < 500


def test_missing_node_is_reported(monkeypatch):
    monkeypatch.setattr(js_trace.shutil, "which", lambda name: None)
    raw = trace_js("console.log(1);\n", "5\n")
    assert RAW_KEYS <= set(raw)
    assert raw["status"] == "unavailable" and raw["events"] == [] and raw["inputs_given"] == 1


# ------------------------------------------------------------------ stdin
def test_stdin_read_with_readfilesync():
    code = ("const fs = require('fs');\nconst lines = fs.readFileSync(0, 'utf8').trim().split('\\n');\n"
            "let sum = 0;\nfor (const text of lines) {\n  sum += Number(text);\n}\nconsole.log(sum);\n")
    raw = trace_js(code, "3\n4\n5\n")
    check_shape(raw)
    assert raw["status"] == "ok" and raw["stdout"] == "12\n"
    assert raw["inputs_used"] == ["3", "4", "5"] and raw["inputs_given"] == 3
    assert raw["input_spans"] == [] and raw["waiting"] is None
    assert [ev["inp"] for ev in raw["events"]][:3] == [0, 0, 3]      # consumed by line 2
    top = raw["final"]["frames"][0]["locals"]
    assert top["lines"]["r"] == "['3', '4', '5']" and top["sum"]["r"] == "12"
    assert top["fs"] == {"t": "module", "r": "fs"}


def test_stdin_read_line_by_line_with_readline():
    code = ("const readline = require('readline');\nconst rl = readline.createInterface({ input: process.stdin });\n"
            "const names = [];\nrl.on('line', (line) => {\n  names.push(line.toUpperCase());\n});\n"
            "rl.on('close', () => {\n  console.log(names.join(','));\n});\n")
    raw = trace_js(code, "ada\ngrace\n")
    check_shape(raw)
    assert raw["status"] == "ok" and raw["stdout"] == "ADA,GRACE\n"
    assert raw["inputs_used"] == ["ada", "grace"]
    handler = [ev for ev in raw["events"] if ev["ev"] == "call" and ev["line"] == 4]
    assert [ev["inp"] for ev in handler] == [1, 2]                   # one line consumed per call
    assert [ev["frames"][-1]["locals"]["line"]["r"] for ev in handler] == ["'ada'", "'grace'"]
    assert [len(ev["frames"]) for ev in handler] == [2, 2]           # <module> stays the first frame
    assert module_vars(raw["final"])["names"] == "['ADA', 'GRACE']"


QUESTIONS = ("const readline = require('readline');\n"
             "const rl = readline.createInterface({ input: process.stdin, output: process.stdout });\n"
             "rl.question('Name? ', (name) => {\n  rl.question('Age? ', (age) => {\n"
             "    console.log(name + ' is ' + age);\n    rl.close();\n  });\n});\n")


def test_interactive_run_waits_for_more_input():
    first = trace_js(QUESTIONS, "", interactive=True)
    assert first["status"] == "needs_input"
    assert first["waiting"] == {"prompt": "Name? "} and first["inputs_used"] == []
    assert first["final"] is not None and first["error"] is None

    second = trace_js(QUESTIONS, "Ada\n", interactive=True)
    assert second["status"] == "needs_input"
    assert second["inputs_used"] == ["Ada"] and second["inputs_given"] == 1
    assert second["waiting"]["prompt"].endswith("Age? ")
    trace = build(second, QUESTIONS)
    assert trace["status"] == "needs_input" and trace["waiting"]["line"] is not None

    third = trace_js(QUESTIONS, "Ada\n36\n", interactive=True)
    assert third["status"] == "ok" and third["waiting"] is None
    assert third["stdout"].endswith("Ada is 36\n") and third["inputs_used"] == ["Ada", "36"]

    # without `interactive` a missing line is the end of the input, as with a redirected file
    plain = trace_js(QUESTIONS, "Ada\n")
    assert plain["status"] == "ok" and plain["waiting"] is None


def test_interactive_synchronous_read_with_no_input_waits():
    code = "const text = require('fs').readFileSync(0, 'utf8');\nconsole.log(text.length);\n"
    assert trace_js(code, "", interactive=True)["status"] == "needs_input"
    given = trace_js(code, "hello\n", interactive=True)
    assert given["status"] == "ok" and given["stdout"] == "6\n"


# ---------------------------------------------------------- project files
def test_project_files_can_be_required_and_read():
    code = ("const { Stack } = require('./stack');\nconst fs = require('fs');\n"
            "const words = fs.readFileSync('data.txt', 'utf8').trim().split('\\n');\n"
            "const s = new Stack();\nfor (const w of words) {\n  s.push(w.toUpperCase());\n}\n"
            "console.log(s.size(), __filename.endsWith('tree.js'));\n")
    files = {
        "stack.js": "class Stack {\n  constructor() { this.items = []; }\n  push(x) { this.items.push(x); }\n"
                    "  size() { return this.items.length; }\n}\nmodule.exports = { Stack };\n",
        "data.txt": "ada\ngrace\n",
    }
    raw = trace_js(code, files=files, filename="tree.js")
    check_shape(raw)
    assert raw["status"] == "ok" and raw["stdout"] == "2 true\n"
    # only the script itself is stepped through: stack.js runs like library code
    assert {ev["func"] for ev in raw["events"]} == {"<module>"}
    assert [ev["line"] for ev in raw["events"]] == [1, 2, 3, 4, 5, 6, 5, 6, 5, 8]
    top = raw["final"]["frames"][0]["locals"]
    assert top["words"]["r"] == "['ada', 'grace']"
    assert (top["s"]["t"], top["s"]["cls"], top["s"]["r"]) == ("object", "Stack", "Stack(items=['ADA', 'GRACE'])")
    assert top["fs"] == {"t": "module", "r": "fs"}

    # an error raised inside a project file is located on the script's own line, under its own name
    failing = trace_js('const helper = require("./helper");\nhelper.fail(3);\n', filename="app.js",
                       files={"helper.js": 'exports.fail = (n) => { throw new TypeError("bad " + n); };\n'})
    assert failing["status"] == "error"
    assert (failing["error"]["type"], failing["error"]["message"], failing["error"]["line"]) == ("TypeError", "bad 3", 2)
    assert [f["code"] for f in failing["error"]["traceback"]] == ["helper.fail(3);"]
    assert [(ev["ev"], ev["line"]) for ev in failing["events"]] == [("line", 1), ("line", 2), ("exception", 2)]

    # a name that is not a plain script name is not used
    plain = trace_js("console.log(require('path').basename(__filename));\n", filename="../notes.txt")
    assert plain["stdout"] == "main.js\n"


def test_output_has_no_colour_codes(monkeypatch):
    monkeypatch.setenv("FORCE_COLOR", "1")       # makes console.log colour numbers, strings in objects ...
    code = "console.log(5);\nconsole.log({ a: 1, s: 'x' }, [true, null]);\nconsole.error(2.5);\n"
    raw = trace_js(code)
    assert raw["status"] == "ok"
    assert "\x1b[" not in raw["stdout"]
    assert raw["stdout"] == "5\n{ a: 1, s: 'x' } [ true, null ]\n2.5\n"
    assert [ev["out"] for ev in raw["events"]] == [0, 2, 34]      # offsets count plain characters
    assert raw["final"]["out"] == len(raw["stdout"])


def test_can_trace_tells_whether_node_is_there(monkeypatch):
    assert js_trace.can_trace() is True
    monkeypatch.setattr(js_trace.shutil, "which", lambda name: None)
    assert js_trace.can_trace() is False


# ------------------------------------------------------------ integration
def test_build_trace_gives_sensible_steps():
    raw = trace_js(FUNCTION_CALL)
    trace = build(raw, FUNCTION_CALL)
    assert trace["status"] == "ok" and trace["stdout"] == "5\n" and trace["error"] is None
    steps = trace["steps"]
    assert [(s["event"], s["line"], s["func"]) for s in steps] == [
        ("line", 5, "<module>"), ("line", 2, "add"), ("return", 3, "add"),
        ("resume", 5, "<module>"), ("line", 6, "<module>")]
    assert steps[0]["calls"] == "add" and steps[0]["depth"] == 1
    assert [f["func"] for f in steps[0]["stack"]] == ["<module>", "add"]
    assert {(c["name"], c["kind"], c["after"]) for c in steps[0]["changes"]} >= {("a", "param", "2"), ("b", "param", "3")}
    assert [(c["name"], c["kind"], c["after"]) for c in steps[1]["changes"]] == [("sum", "new", "5")]
    assert steps[2]["ret"]["r"] == "5"
    assert [(c["name"], c["kind"], c["after"]) for c in steps[3]["changes"]] == [("result", "new", "5")]
    assert [s["out"] for s in steps] == [0, 0, 0, 0, 2]
    assert trace["final_vars"] == {"result": {"t": "int", "r": "5"}}
    assert trace["stats"]["max_depth"] == 1 and trace["stats"]["line_counts"][5] == 1

    loop = build(trace_js(COUNTING_LOOP), COUNTING_LOOP)
    assert [h["value"] for h in variable_history(loop, "total")] == ["0", "1", "3", "6"]
    assert [h["line"] for h in variable_history(loop, "total")] == [1, 3, 3, 3]
    assert [h["value"] for h in variable_history(loop, "i")] == ["1", "2", "3"]
    assert loop["final_vars"] == {"total": {"t": "int", "r": "6"}}
    assert [s["out"] for s in loop["steps"] if s["line"] == 4] == [2, 4, 6]


def test_callbacks_and_async_functions_keep_their_frames():
    code = ("const doubled = [1, 2].map((x) => x * 2);\nconst wait = (ms) => new Promise((ok) => setTimeout(ok, ms));\n"
            "async function main() {\n  let total = 0;\n  await wait(5);\n  total += doubled[1];\n  console.log(total);\n}\n"
            "main();\nconsole.log('started');\n")
    raw = trace_js(code)
    check_shape(raw)
    assert raw["status"] == "ok" and raw["stdout"] == "started\n4\n"
    arrow = [ev for ev in raw["events"] if ev["ev"] == "return" and ev["line"] == 1]
    assert [ev["ret"]["r"] for ev in arrow] == ["2", "4"] and {ev["func"] for ev in arrow} == {"<anonymous>"}
    in_main = [ev for ev in raw["events"] if ev["func"] == "main"]
    assert len({ev["fid"] for ev in in_main}) == 1                   # the same activation after the await
    assert [ev["line"] for ev in in_main if ev["ev"] == "line"] == [4, 5, 6, 7]
    assert sum(ev["ev"] == "call" for ev in in_main) == 1
    assert [ev["line"] for ev in raw["events"] if ev["fid"] == 0 and ev["ev"] == "line"] == [1, 2, 9, 10]
