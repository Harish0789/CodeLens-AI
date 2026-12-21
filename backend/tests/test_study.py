"""Learning aids: the console that asks for input, worked calculations and the study sheet."""
import pytest

from app import main
from app.agents import concepts
from app.agents.sheet import build_sheet
from app.analyzer.source import SourceIndex
from app.data.samples import AI_LAB, EXAMPLES
from app.evaluation import store
from app.execution.trace import trace_program

TWO_QUESTIONS = 'n = int(input("n: "))\nm = int(input("m: "))\nprint(n + m)\n'
RUNNING_TOTAL = "x = 10\nfor i in range(3):\n    x = x + i\nprint(x)\n"
FACTORIAL = "def fact(n):\n    if n <= 1:\n        return 1\n    return n * fact(n - 1)\n\nprint(fact(5))\n"
LAB = {e["id"]: e for e in AI_LAB}


# ------------------------------------------------------------ interactive input
def test_the_run_stops_and_asks_when_input_runs_out():
    trace = trace_program(TWO_QUESTIONS, "4", interactive=True)
    assert trace["status"] == "needs_input"
    assert trace["waiting"] == {"prompt": "m: ", "line": 2}
    assert trace["stdout"] == "n: 4\nm: "      # the answered question, then the open prompt
    assert trace["error"] is None


def test_answers_are_marked_inside_the_output():
    trace = trace_program(TWO_QUESTIONS, "4\n5", interactive=True)
    assert trace["status"] == "ok" and trace["waiting"] is None
    out = trace["stdout"]
    assert out == "n: 4\nm: 5\n9\n"
    assert [out[a:b] for a, b in trace["input_spans"]] == ["4", "5"]


def test_without_the_interactive_flag_missing_input_is_still_an_error():
    trace = trace_program(TWO_QUESTIONS, "4")
    assert trace["status"] == "error" and trace["error"]["type"] == "EOFError"


def test_a_seed_makes_random_programs_repeat_exactly():
    code = "import random\nprint(random.randint(1, 10**9))\n"
    first = trace_program(code, seed=7)["stdout"]
    assert trace_program(code, seed=7)["stdout"] == first      # re-running after each answer is safe
    assert trace_program(code, seed=8)["stdout"] != first


def test_run_endpoint_waits_for_input_without_logging_a_run():
    waiting = main.run_code(main.CodeRequest(code=TWO_QUESTIONS, interactive=True))
    assert waiting["status"] == "needs_input" and waiting["waiting"]["prompt"] == "n: "
    assert store.metrics()["programs"]["runs"] == 0                        # an unfinished run is not a run
    done = main.run_code(main.CodeRequest(code=TWO_QUESTIONS, stdin="4\n5", interactive=True))
    assert done["status"] == "ok" and done["stdout"].endswith("9\n")
    assert store.metrics()["programs"]["runs"] == 1


# --------------------------------------------------------- worked calculations
def test_each_step_shows_the_statement_with_real_values():
    calcs = [s["calc"] for s in trace_program(RUNNING_TOTAL)["steps"]]
    assert calcs[2] == "x = 10 + 0 = 10"
    assert calcs[4] == "x = 10 + 1 = 11"
    assert calcs[6] == "x = 11 + 2 = 13"
    assert calcs[-1] == "print(13)"


def test_lookups_are_resolved_in_a_second_stage():
    code = 'h = {"B": 6}\ng = 2\nf = g + h["B"]\nif f > 3:\n    print(f)\n'
    calcs = [s["calc"] for s in trace_program(code)["steps"]]
    assert calcs[2] == "f = 2 + h['B'] = 2 + 6 = 8"
    assert calcs[3].startswith("8 > 3") and calcs[3].endswith("True")


# ------------------------------------------------------------------ study sheet
def test_astar_sheet_reproduces_the_hand_worked_table():
    sheet = build_sheet(LAB["astar"]["code"], LAB["astar"]["stdin"])
    assert sheet["ok"] and sheet["recognised"] and sheet["title"] == "A* search"
    table = sheet["table"]
    assert (table["mode"], table["loop_line"]) == ("loop", 8)
    assert [c["name"] for c in table["columns"]] == ["f", "g", "node", "pq", "parent", "cost_so_far", "path"]
    popped = [tuple(row["cells"][k]["value"]["r"] for k in ("f", "g", "node")) for row in table["rows"][1:]]
    assert popped == [("7", "0", "'A'"), ("8", "2", "'B'"), ("5", "3", "'E'"), ("6", "6", "'G'")]
    first_neighbour = table["rows"][1]["actions"][3]
    assert first_neighbour["text"] == "neighbor, weight = 'B', 2"
    assert "priority = 2 + heuristic['B'] = 2 + 6 = 8" in [s["text"] for s in first_neighbour["sub"]]
    assert sheet["marks"] == {"start": "'A'", "goal": "'G'"}
    assert len(sheet["inputs"]) == 20 and sheet["inputs"][0] == {"prompt": "Enter number of nodes:", "value": "7"}
    assert sheet["output"].strip().endswith("Minimum Cost: 6")
    roles = {v["name"]: v["role"] for v in sheet["variables"]}
    assert roles["pq"] == "priority queue" and roles["parent"] == "dictionary" and roles["start"] == "fixed value"
    assert any("admissible" in note for note in sheet["notes"])


def test_every_bundled_example_gets_a_sheet():
    for example in EXAMPLES + AI_LAB:
        sheet = build_sheet(example["code"], example.get("stdin", ""))
        assert sheet["ok"], example["id"]
        assert sheet["table"]["rows"] and sheet["variables"] is not None, example["id"]
        assert sheet["how"] and sheet["notes"], example["id"]


def test_an_unrecognised_program_is_explained_line_by_line():
    sheet = build_sheet(RUNNING_TOTAL)
    assert not sheet["recognised"] and sheet["idea"] is None
    assert sheet["how"][0] == "**Line 1** sets `x` to `10`."
    assert [row["cells"]["x"]["value"]["r"] for row in sheet["table"]["rows"]] == ["10", "10", "11", "13"]
    assert {v["name"]: v["role"] for v in sheet["variables"]} == {"x": "accumulator", "i": "counter"}


def test_recursion_is_tabulated_call_by_call():
    sheet = build_sheet(FACTORIAL)
    table = sheet["table"]
    assert table["mode"] == "calls"
    assert [row["cells"]["returns"]["value"]["r"] for row in table["rows"]] == ["120", "24", "6", "2", "1"]
    assert [row["indent"] for row in table["rows"]] == [0, 1, 2, 3, 4]
    assert [(v["name"], v["role"]) for v in sheet["variables"]] == [("n", "parameter")]


def test_the_reader_can_choose_what_a_row_is():
    every_line = build_sheet(RUNNING_TOTAL, rows="steps")["table"]
    assert every_line["mode"] == "steps" and len(every_line["rows"]) == 9
    bubble = next(e for e in EXAMPLES if e["id"] == "bubble_sort")
    auto = build_sheet(bubble["code"])
    inner = next(lp for lp in auto["loops"] if lp["nested"])
    chosen = build_sheet(bubble["code"], rows=f"loop:{inner['line']}")["table"]
    assert chosen["loop_line"] == inner["line"] != auto["table"]["loop_line"]
    assert build_sheet(RUNNING_TOTAL, rows="calls")["table"]["mode"] == "loop"   # no calls: falls back


def test_a_crashing_program_still_gets_a_sheet_up_to_the_crash():
    sheet = build_sheet("nums = [3, 5, 7]\nfor i in range(len(nums) + 1):\n    print(nums[i])\n")
    assert sheet["ok"] and sheet["status"] == "error"
    assert (sheet["error"]["type"], sheet["error"]["line"]) == ("IndexError", 3)
    last = sheet["table"]["rows"][-1]["actions"][-1]
    assert last["kind"] == "error" and "IndexError" in last["text"]


@pytest.mark.parametrize("code, reason", [("x = (1\n", "syntax"), ('n = int(input("n: "))\n', "needs_input")])
def test_a_sheet_that_cannot_be_built_says_why(code, reason):
    sheet = build_sheet(code)
    assert sheet["ok"] is False and sheet["reason"] == reason and sheet["message"]


def test_sheet_endpoint_builds_the_python_sheet():
    made = main.sheet(main.SheetRequest(code=RUNNING_TOTAL))
    assert made["ok"] and made["table"]["mode"] == "loop"     # the other languages: see test_languages.py


# ---------------------------------------------------------- algorithm cards
@pytest.mark.parametrize("example, card", [
    ("astar", "astar"), ("ucs", "ucs"), ("bfs", "bfs"), ("hill_climbing", "hill"), ("forward_chaining", "forward"),
    ("bubble_sort", "bubble"), ("binary_search", "binary"), ("factorial_recursive", "factorial_rec"),
    ("gcd", "gcd"), ("running_total", None), ("word_count", None),
])
def test_algorithms_are_recognised_from_their_structure(example, card):
    code = next(e for e in EXAMPLES + AI_LAB if e["id"] == example)["code"]
    found = concepts.detect(SourceIndex(code))
    assert (found.key if found else None) == card


def test_a_variable_meaning_must_fit_the_type_of_the_value():
    assert concepts.name_hint("left", kind="int") == "left end of the current range"
    assert concepts.name_hint("left", kind="str") is None            # a piece of text is not a range end
    assert "f = g + h" in concepts.name_hint("priority", concepts.CARDS["astar"])


def test_a_loop_that_ends_a_function_is_not_reported_as_cut_off():
    code = ("graph = {'A': ['B'], 'B': []}\nvisited = set()\ndef dfs(node):\n    visited.add(node)\n"
            "    for n in graph[node]:\n        if n not in visited:\n            dfs(n)\ndfs('A')\n")
    trace = trace_program(code)
    endings = [s for s in trace["steps"] if s["event"] == "return" and s["line"] == 5]
    assert len(endings) == 2 and all(s["branch"] is False for s in endings)
    assert all("no more items" in s["note"] and "cut off" not in s["note"] for s in endings)
    sheet = build_sheet(code)
    assert sheet["title"] == "Depth-first search (DFS)"
    assert sheet["table"]["mode"] == "calls"          # a loop inside a recursive function: one row per call
    assert sheet["table"]["rows"][0]["actions"][-1]["text"] == "no more items, so the function returns None"


def test_selection_sort_is_recognised_whatever_the_index_is_called():
    code = ("a = [5, 2, 9, 1]\nfor i in range(len(a)):\n    m = i\n    for j in range(i + 1, len(a)):\n"
            "        if a[j] < a[m]:\n            m = j\n    a[i], a[m] = a[m], a[i]\nprint(a)\n")
    assert concepts.detect(SourceIndex(code)).key == "selection"
