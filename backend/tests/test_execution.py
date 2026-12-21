"""Execution Engine: tracing, limits and the sandbox."""
from app.execution.trace import loop_summary, quick_run, trace_program, variable_history

RUNNING_TOTAL = "x = 10\nfor i in range(3):\n    x = x + i\nprint(x)\n"


def test_trace_records_every_step_and_the_values():
    trace = trace_program(RUNNING_TOTAL)
    assert trace["status"] == "ok"
    assert trace["stdout"] == "13\n"
    assert [h["value"] for h in variable_history(trace, "x")] == ["10", "11", "13"]
    assert loop_summary(trace) == [{"line": 2, "iterations": 3}]
    assert trace["final_vars"]["x"]["r"] == "13"
    assert "is created with the value 10" in trace["steps"][0]["note"]


def test_input_is_read_from_the_supplied_lines():
    trace = trace_program("n = int(input('n: '))\nprint(n * 2)\n", "21")
    assert trace["stdout"] == "n: 21\n42\n"
    assert trace["inputs_used"] == ["21"]
    assert trace["steps"][0]["note"].startswith("Reads the input `21`")


def test_runtime_error_is_located_and_explained():
    trace = trace_program("a = 10\nb = 0\nprint(a / b)\n")
    assert trace["status"] == "error"
    error = trace["error"]
    assert (error["type"], error["line"]) == ("ZeroDivisionError", 3)
    assert error["friendly"] and error["concept"]
    assert trace["steps"][-1]["event"] == "exception"


def test_calls_and_returns_build_a_call_stack():
    code = "def fact(n):\n    if n <= 1:\n        return 1\n    return n * fact(n - 1)\n\nprint(fact(4))\n"
    trace = trace_program(code)
    assert trace["stdout"] == "24\n"
    assert trace["stats"]["max_depth"] == 4
    returns = [s["ret"]["r"] for s in trace["steps"] if s["event"] == "return"]
    assert returns == ["1", "2", "6", "24"]


def test_infinite_loop_is_cut_off_with_a_partial_trace():
    trace = trace_program("i = 0\nwhile i < 5:\n    print(i)\n", max_events=80)
    assert trace["status"] == "step_limit"
    assert trace["truncated"] and len(trace["steps"]) == 80
    assert trace["error"]["type"] == "InfiniteLoop"


def test_runaway_recursion_becomes_a_recursion_error():
    trace = trace_program("def f(n):\n    return f(n + 1)\nf(0)\n")
    assert trace["error"]["type"] == "RecursionError"
    assert trace["error"]["line"] == 2


def test_syntax_error_produces_no_steps():
    trace = trace_program("for i in range(3)\n    print(i)\n")
    assert trace["status"] == "syntax_error"
    assert trace["steps"] == []


def test_strict_mode_blocks_dangerous_modules_and_files(monkeypatch):
    monkeypatch.setenv("CODELENS_SANDBOX", "strict")
    assert trace_program("import os\n")["error"]["type"] == "ImportError"
    assert trace_program("import subprocess\n")["error"]["type"] == "ImportError"
    assert trace_program("open('x.txt', 'w')\n")["error"]["type"] == "NameError"
    assert trace_program("import math\nprint(math.sqrt(16))\n")["stdout"] == "4.0\n"


def test_by_default_a_program_runs_as_it_would_from_a_terminal():
    code = ("import os, sys\nfrom helper import double\n"
            "with open('notes.txt', 'w') as f:\n    f.write('saved')\n"
            "print(double(21), open('notes.txt').read(), open('data.txt').read().strip(), sys.argv[0], sys.maxsize > 0)\n")
    trace = trace_program(code, files={"helper.py": "def double(x):\n    return x * 2\n", "data.txt": "7\n"})
    assert trace["status"] == "ok" and trace["stdout"] == "42 saved 7 main.py True\n"
    # only the learner's own file is stepped through; the helper runs like any library
    assert {s["line"] for s in trace["steps"]} == {1, 2, 3, 4, 5}


def test_a_module_that_is_not_installed_is_explained_and_our_own_files_cannot_be_imported():
    missing = trace_program("import surely_not_installed_xyz\n")["error"]
    assert missing["type"] == "ModuleNotFoundError" and "pip install" in missing["common_causes"]
    shadow = trace_program("import trace\nprint('execution' in trace.__file__)\n")   # the standard library's trace
    assert shadow["stdout"] == "False\n"


def test_file_names_from_a_project_cannot_escape_the_run_folder():
    from app.execution.sandbox import safe_name
    assert safe_name("helper.py") == "helper.py" and safe_name("my notes.txt") == "my notes.txt"
    assert safe_name("../../evil.py") == "evil.py" and safe_name("C:\\Windows\\x.py") == "x.py"
    assert safe_name(".env") is None and safe_name("payload.json") is None and safe_name("a|b.py") is None


def test_quick_run_matches_traced_output():
    assert quick_run(RUNNING_TOTAL)["stdout"] == "13\n"
    assert quick_run("print(1 / 0)\n")["error"]["type"] == "ZeroDivisionError"


def test_data_structures_are_serialised_for_the_visualizer():
    code = "class Node:\n    def __init__(self, v):\n        self.value = v\n        self.next = None\n\n" \
           "head = Node(1)\nhead.next = Node(2)\ngrid = [[1, 2], [3, 4]]\nseen = {'a': [1]}\n"
    final = trace_program(code)["final_vars"]
    assert final["head"]["t"] == "object" and final["head"]["attrs"]["next"]["attrs"]["value"]["r"] == "2"
    assert [row["r"] for row in final["grid"]["items"]] == ["[1, 2]", "[3, 4]"]
    assert final["seen"]["entries"][0][0]["r"] == "'a'"
