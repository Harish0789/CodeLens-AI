"""Tracing beyond Python: the C / C++ tracer, the language-neutral notes and the study sheet built on them.

The toolchain tests are skipped on a computer without gcc / g++ and a gdb that has Python.
"""
import ast

import pytest

from app import main
from app.agents.sheet_generic import build_generic_sheet
from app.execution import c_trace, generic
from app.execution.trace import echo_input, trace_any

needs_c = pytest.mark.skipif(not c_trace.can_trace("c"), reason="needs gcc and a gdb with Python")
needs_cpp = pytest.mark.skipif(not c_trace.can_trace("cpp"), reason="needs g++ and a gdb with Python")

LINKED = r"""#include <stdio.h>
#include <stdlib.h>

struct Node {
    int data;
    struct Node *next;
};

int total = 0;

int square(int x) {
    int r = x * x;
    return r;
}

int main(void) {
    int n;
    printf("How many? ");
    scanf("%d", &n);
    struct Node *head = NULL;
    for (int i = 0; i < n; i++) {
        struct Node *node = malloc(sizeof(struct Node));
        node->data = square(i);
        node->next = head;
        head = node;
        total += node->data;
    }
    printf("total = %d\n", total);
    return 0;
}
"""

BUBBLE = r"""#include <stdio.h>

int main(void) {
    int a[4] = {5, 1, 4, 2};
    int n = 4;
    int swaps = 0;
    for (int i = 0; i < n - 1; i++) {
        for (int j = 0; j < n - 1 - i; j++) {
            if (a[j] > a[j + 1]) {
                int tmp = a[j];
                a[j] = a[j + 1];
                a[j + 1] = tmp;
                swaps++;
            }
        }
    }
    printf("%d %d %d %d (%d swaps)\n", a[0], a[1], a[2], a[3], swaps);
    return 0;
}
"""


# ------------------------------------------------------------ reading the source
def test_the_scanner_finds_loops_conditions_and_their_bodies():
    source = ("int main() {\n"                       # 1
              "    for (int i = 0; i < n; i++) {\n"  # 2
              "        if (a[i] > best)\n"           # 3
              "            best = a[i];\n"           # 4
              "        else if (a[i] == 0) {\n"      # 5
              "            zeros++;\n"               # 6
              "        } else {\n"                   # 7
              "            other++;  // not a loop: while (x)\n"   # 8
              "        }\n"                          # 9
              "    }\n"                              # 10
              "    do {\n"                           # 11
              "        n--;\n"                       # 12
              "    } while (n > 0);\n"               # 13
              "    for (int x : items) total += x;\n"   # 14
              "    while (*p) {\n"                   # 15
              "        p++;\n"                       # 16
              "    }\n"                              # 17
              "}\n")
    index = generic.CIndex(source, "cpp")
    loop = index.headers[2]
    assert (loop["kind"], loop["cond"], loop["body"], loop["end"]) == ("for", "i < n", 3, 10)
    assert (index.headers[3]["kind"], index.headers[3]["body"], index.headers[3]["else"]) == ("if", 4, "else if")
    assert index.headers[5]["cond"] == "a[i] == 0" and index.headers[5]["else"] == "else"
    assert 8 not in index.headers                                   # a keyword inside a comment is not code
    assert (index.headers[13]["kind"], index.headers[13]["body"]) == ("dowhile", 12)
    assert (index.headers[14]["kind"], index.headers[14]["target"]) == ("foreach", "x")
    assert [f["name"] for f in index.functions] == ["main"] and index.function_at(12)["end"] == 18
    assert {h["line"] for h in index.loops()} == {2, 15}            # loops whose body is on lines of its own


@pytest.mark.parametrize("line, python", [
    ("int r = x * x;", "r = x * x"),
    ("total += node->data;", "total += node.data"),
    ("struct Node *head = NULL;", "head = None"),
    ("i++;", "i += 1"),
    ("return n * fact(n - 1);", "return n * fact(n - 1)"),
    ("double avg = (double) sum / n;", "avg = sum / n"),
    ("let ok = a === b && !done;", "ok = a == b and (not done)"),
    ("Node node = new Node(5);", "node = Node(5)"),
])
def test_simple_statements_are_read_as_python_so_the_working_can_be_shown(line, python):
    assert ast.unparse(generic.pythonish(line)) == python


def test_what_cannot_be_read_is_left_alone_and_the_working_speaks_the_language():
    assert generic.pythonish('printf("%d\\n", x);') is None        # a call: nothing to work out
    assert generic.pythonish("int a[3] = {1, 2, 3};") is None       # the array itself is shown instead
    assert generic.pythonish("*p = 5;") is None
    assert generic.native("x > 0 and not done  →  True", "c") == "x > 0 && !done  →  true"
    assert generic.native("head = None = None", "cpp") == "head = nullptr"
    assert generic.native("name = 'Asha'", "java") == 'name = "Asha"' and generic.native("c = 'a'", "c") == "c = 'a'"


def test_typed_input_is_written_into_the_output_where_it_was_read():
    raw = {"status": "ok", "stdout": "n? m? sum 7\n", "inputs_used": ["3", "4"], "input_spans": [],
           "events": [{"out": 0, "inp": 0}, {"out": 3, "inp": 1}, {"out": 6, "inp": 2}, {"out": 12, "inp": 2}],
           "final": {"frames": [], "out": 12, "inp": 2}, "waiting": None}
    made = echo_input(raw)
    assert made["stdout"] == "n? 3\nm? 4\nsum 7\n" and made["input_spans"] == [[3, 4], [8, 9]]
    assert [e["out"] for e in made["events"]] == [0, 5, 10, 16] and made["final"]["out"] == 16


# -------------------------------------------------------------------- C tracer
@needs_c
def test_a_c_program_is_traced_line_by_line_with_its_values():
    raw = c_trace.trace_c(LINKED, "3")
    assert raw["status"] == "ok" and raw["stdout"] == "How many? 3\ntotal = 5\n"
    assert raw["input_spans"] == [[10, 11]] and raw["inputs_used"] == ["3"]
    returns = [(e["func"], e["ret"]["r"]) for e in raw["events"] if e["ev"] == "return"]
    assert returns == [("square", "0"), ("square", "1"), ("square", "4")]
    first = next(e for e in raw["events"] if e["line"] == 18)           # after `int n;` has run
    assert first["frames"][0] == {"id": 0, "func": "<module>", "line": 18, "locals": {"total": {"t": "int", "r": "0"}}}
    assert first["frames"][1]["locals"] == {"n": {"t": "int", "r": "?"}}   # declared, no value yet; head not yet
    module, program = raw["final"]["frames"]
    assert module["locals"]["total"]["r"] == "5"
    head = program["locals"]["head"]
    assert head["t"] == "object" and head["cls"] == "Node" and head["attrs"]["data"]["r"] == "4"
    assert head["attrs"]["next"]["attrs"]["next"]["attrs"]["next"] == {"t": "NoneType", "r": "NULL"}


@needs_c
def test_a_c_program_asks_for_input_in_the_console_like_a_terminal():
    waiting = c_trace.trace_c(LINKED, "", interactive=True)
    assert waiting["status"] == "needs_input" and waiting["waiting"] == {"prompt": "How many? "}
    assert waiting["events"][-1]["line"] == 19 and waiting["stdout"] == "How many? "
    assert c_trace.trace_c(LINKED, "2", interactive=True)["status"] == "ok"


@needs_c
def test_crashes_compile_errors_and_runaway_recursion_are_located():
    crash = trace_any("c", "int main(void) {\n    int *p = 0;\n    *p = 4;\n    return 0;\n}\n")
    assert crash["status"] == "error" and (crash["error"]["type"], crash["error"]["line"]) == ("SegmentationFault", 3)
    assert crash["steps"][-1]["event"] == "exception" and "NULL pointer" in crash["error"]["common_causes"]
    broken = trace_any("c", "int main(void) {\n    int x = 5\n    return x;\n}\n")
    assert broken["status"] == "compile_error" and broken["error"]["line"] == 3 and broken["steps"] == []
    deep = trace_any("c", "int down(int n) {\n    return down(n + 1) + 1;\n}\nint main(void) {\n    return down(0);\n}\n")
    assert deep["error"]["type"] == "StackOverflow" and deep["error"]["line"] == 2


@needs_c
def test_heap_arrays_grids_and_a_second_file():
    code = ('#include <stdio.h>\n#include <stdlib.h>\n#include "util.h"\n\nint main(void) {\n'
            '    int n = 3;\n    int *a = malloc(n * sizeof(int));\n'
            '    for (int i = 0; i < n; i++) a[i] = triple(i);\n'
            '    int grid[2][2] = {{1, 2}, {3, 4}};\n    char word[16];\n'
            '    FILE *f = fopen("data.txt", "r");\n    fscanf(f, "%15s", word);\n'
            '    printf("%d %s %d\\n", a[2], word, grid[1][0]);\n    return 0;\n}\n')
    files = {"util.h": "int triple(int x);\n", "util.c": "int triple(int x) {\n    return x * 3;\n}\n", "data.txt": "hello\n"}
    trace = trace_any("c", code, files=files, filename="heap.c")
    assert trace["status"] == "ok" and trace["stdout"] == "6 hello 3\n"
    final = trace["final_vars"]
    assert final["a"]["t"] == "list" and [x["r"] for x in final["a"]["items"]] == ["0", "3", "6"]   # a malloc'ed block
    assert [row["r"] for row in final["grid"]["items"]] == ["[1, 2]", "[3, 4]"] and final["word"]["r"] == '"hello"'
    assert {s["func"] for s in trace["steps"]} == {"main"}      # the helper file runs like a library


@needs_cpp
def test_cpp_containers_objects_and_exceptions():
    code = ('#include <iostream>\n#include <vector>\n#include <map>\n#include <string>\n#include <stdexcept>\n'
            'using namespace std;\n\nint risky(int x) {\n    if (x > 1) throw runtime_error("too big");\n    return x;\n}\n\n'
            'int main() {\n    vector<int> v = {3, 1};\n    map<string, int> ages;\n    ages["asha"] = 20;\n'
            '    string name = "codelens";\n    v.push_back(risky(1));\n'
            '    try {\n        v.push_back(risky(2));\n    } catch (const exception &e) {\n        cout << "caught" << endl;\n    }\n'
            '    cout << v.at(9) << endl;\n    return 0;\n}\n')
    trace = trace_any("cpp", code)
    assert trace["status"] == "error" and trace["error"]["type"] == "out_of_range" and trace["error"]["line"] == 24
    seen = next(s for s in reversed(trace["steps"]) if s["line"] == 22)["stack"][-1]["locals"]
    assert seen["v"]["r"] == "[3, 1, 1]" and seen["ages"]["r"] == '{"asha": 20}' and seen["name"]["r"] == '"codelens"'
    thrown = next(s for s in trace["steps"] if s["event"] == "exception")
    assert thrown["line"] == 9 and thrown["exc"] == {"type": "runtime_error", "msg": "too big"}
    assert trace["stdout"].startswith("caught\n")


# ------------------------------------------------------- notes, sheet and API
@needs_c
def test_steps_of_a_c_trace_carry_notes_branches_and_the_working():
    trace = trace_any("c", LINKED, "2")
    by_line = {}
    for step in trace["steps"]:
        by_line.setdefault(step["line"], []).append(step)
    assert by_line[17][0]["note"] == "`n` is declared (no value yet)."
    assert by_line[19][0]["note"] == "Reads the input `2`. `n` is set to 2."
    checks = by_line[21]
    assert [s.get("branch") for s in checks] == [True, True, False] and [s.get("iter") for s in checks] == [1, 2, None]
    assert checks[0]["calc"] == "0 < 2  →  true" and checks[1]["calc"] == "1 < 2  →  true"
    assert by_line[12][1]["calc"] == "r = 1 * 1 = 1"
    assert by_line[13][0]["note"] == "`square` returns 0 and its frame is removed from the call stack."
    assert by_line[26][1]["calc"] == "total = 0 + node.data = 0 + 1 = 1"
    assert trace["final_vars"]["total"]["r"] == "1" and trace["final_vars"]["head"]["cls"] == "Node"


@needs_c
def test_the_study_sheet_of_a_c_program():
    sheet = build_generic_sheet(BUBBLE, "c")
    assert sheet["ok"] and sheet["title"] == "Bubble sort" and sheet["table"]["mode"] == "loop"
    assert [c["name"] for c in sheet["table"]["columns"]] == ["swaps", "i", "a"]
    last = sheet["table"]["rows"][-1]["cells"]
    assert last["a"]["value"]["r"] == "[1, 2, 4, 5]" and last["swaps"]["value"]["r"] == "4"
    working = [sub["text"] for row in sheet["table"]["rows"] for a in row["actions"] for sub in a["sub"]]
    assert "5 > 1 → true" in working and "tmp = a[0] = 5" in working
    roles = {v["name"]: v["role"] for v in sheet["variables"]}
    assert roles["tmp"] == "temporary" and roles["i"] == "counter" and roles["a"] == "list"
    linked = build_generic_sheet(LINKED, "c", "3")
    assert linked["title"] == "Linked list" and linked["inputs"] == [{"prompt": "How many?", "value": "3"}]
    assert linked["structures"][0]["kind"] == "linked list" and "NULL" in linked["structures"][0]["facts"][1]


@needs_c
def test_the_api_traces_c_and_reports_which_languages_can_be_stepped_through():
    languages = {entry["id"]: entry for entry in main.health()["languages"]}
    assert languages["python"]["trace"] and languages["c"]["trace"]
    run = main.run_code(main.CodeRequest(code=LINKED, language="c", stdin="1", interactive=True, filename="linked.c"))
    assert run["traced"] and run["status"] == "ok" and run["steps"] and run["learned"] == {}
    sheet = main.sheet(main.SheetRequest(code=BUBBLE, language="c", filename="bubble.c"))
    assert sheet["ok"] and sheet["language"] == "c"


def test_a_language_without_a_tracer_gets_a_plain_run_and_no_sheet(monkeypatch):
    monkeypatch.setattr("app.agents.sheet_generic.trace_any", lambda *a, **k: None)
    made = build_generic_sheet("int main(){return 0;}", "c")
    assert made["ok"] is False and made["reason"] == "language"
