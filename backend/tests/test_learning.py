"""Structures the shape rules cannot name: stacks and queues are known by how they behave;
anything else is learned once from a language model, checked against the run, and remembered."""
import json

import pytest

from app import main
from app.agents import learning
from app.agents.runner import run_agent
from app.agents.sheet import build_sheet
from app.analyzer.source import SourceIndex
from app.execution.trace import trace_program

STACK = '''class Stack:
    def __init__(self):
        self.items = []

    def push(self, x):
        self.items.append(x)

    def pop(self):
        return self.items.pop()

    def is_empty(self):
        return len(self.items) == 0

s = Stack()
for ch in "abc":
    s.push(ch)
out = ""
while not s.is_empty():
    out += s.pop()
print(out)
'''

TICKETS = '''class TicketLine:
    def __init__(self):
        self.people = []

    def join(self, name):
        self.people.append(name)

    def serve(self):
        return self.people.pop(0)

line = TicketLine()
for name in ["Asha", "Ravi", "Mina"]:
    line.join(name)
print(line.serve())
'''

# a structure no built-in rule names: a list kept in heap order by its own sift-up
MINHEAP = '''class MinHeap:
    def __init__(self):
        self.data = []

    def push(self, x):
        self.data.append(x)
        i = len(self.data) - 1
        while i > 0 and self.data[(i - 1) // 2] > self.data[i]:
            p = (i - 1) // 2
            self.data[p], self.data[i] = self.data[i], self.data[p]
            i = p

    def smallest(self):
        return self.data[0]

h = MinHeap()
for x in [7, 3, 9, 1, 5]:
    h.push(x)
print(h.smallest())
'''

# another class that does the same job under other names
BOX = MINHEAP.replace("class MinHeap", "class PriorityBox").replace("MinHeap()", "PriorityBox()").replace("self.data", "self.stuff")

# keeps its items sorted and drops the oldest with pop(0): neither a plain stack nor a plain queue
RECENT = '''class Recent:
    def __init__(self):
        self.scores = []

    def add(self, x):
        self.scores.append(x)
        self.scores.sort()
        if len(self.scores) > 3:
            self.scores.pop(0)

r = Recent()
for x in [5, 2, 9, 7, 1]:
    r.add(x)
print(r.scores)
'''

POINT = "class Point:\n    def __init__(self, x, y):\n        self.x = x\n        self.y = y\np = Point(1, 2)\nprint(p.x)\n"


def teacher_says(**answer):
    """A stand-in for the language model: always gives this answer."""
    reply = {"is_data_structure": True, "name": "min-heap", "idea": "The smallest item is always at the front.",
             "how": ["push adds an item and moves it up past larger parents", "the smallest item is at position 0"],
             "notes": ["push is O(log n)"], "complexity": "push takes O(log n) time",
             "field": "data", "view": "array", "behaviour": "priority", "front": "start", **answer}
    asked = []

    def ask(system, user):
        asked.append(user)
        return json.dumps(reply), "test model"
    ask.asked = asked
    return ask


# ------------------------------------------------ known without being taught
def test_a_stack_and_a_queue_are_recognised_from_how_they_behaved():
    stack = build_sheet(STACK)
    assert stack["title"] == "Stack" and stack["unknown"] == [] and stack["recognised"]
    item = stack["structures"][0]
    assert (item["name"], item["kind"], item["view"], item["field"], item["front"]) == ("s", "stack", "stack", "items", "end")
    assert "3 item(s) were put on and 3 taken off, always at the same end" in item["facts"][1]
    assert {v["name"]: v["role"] for v in stack["variables"]}["s"] == "stack"

    queue = build_sheet(TICKETS)                           # nothing in its names says "queue"
    assert queue["title"] == "Queue"
    item = queue["structures"][0]
    assert (item["kind"], item["field"], item["front"]) == ("queue", "people", "start")
    assert "first in, first out" in item["facts"][1]


def test_behaviour_that_was_not_seen_is_not_claimed():
    only_pushes = STACK[:STACK.index('out = ""')]            # the run never takes anything off
    sheet = build_sheet(only_pushes)
    assert [u["cls"] for u in sheet["unknown"]] == ["Stack"] and sheet["structures"] == []
    assert build_sheet(POINT)["unknown"] == []             # a record of values is not a candidate at all


def test_a_class_that_rearranges_its_items_is_not_mistaken_for_a_stack():
    sheet = build_sheet(MINHEAP)                           # it has a method called push
    assert [(u["variable"], u["cls"]) for u in sheet["unknown"]] == [("h", "MinHeap")]
    assert sheet["unknown"][0]["attrs"] == {"data": "list"}


def test_the_visualizer_is_told_how_to_draw_a_recognised_class():
    run = main.run_code(main.CodeRequest(code=TICKETS))
    assert run["learned"] == {"TicketLine": {"name": "queue", "view": "queue", "field": "people",
                                             "front": "start", "card": None}}


# ------------------------------------------------------------------ the critic
def _criticise(code, variable, **claim):
    trace = trace_program(code)
    value = trace["final_vars"][variable]
    methods = learning.class_facts(SourceIndex(code))[value["cls"]]["methods"]
    card = {"field": "items", "view": "array", "behaviour": "none", **claim}
    return {c["claim"]: c for c in learning.criticise(card, value, trace["steps"], methods)}


def test_the_order_in_which_items_leave_is_checked_against_the_run():
    lifo = _criticise(STACK, "s", behaviour="lifo")["the item added last is the first to leave (LIFO)"]
    assert lifo["result"] == "confirmed" and "3 from the end, 0 from the front" in lifo["evidence"]
    wrong = _criticise(STACK, "s", behaviour="fifo")["the item added first is the first to leave (FIFO)"]
    assert wrong["result"] == "contradicted"
    fifo = _criticise(TICKETS, "line", field="people", behaviour="fifo")
    assert fifo["the item added first is the first to leave (FIFO)"]["result"] == "confirmed"


def test_heap_order_is_judged_between_calls_not_in_the_middle_of_one():
    checks = _criticise(MINHEAP, "h", field="data", behaviour="priority")
    best = checks["the item with the best priority is always the next to leave"]
    assert best["result"] == "confirmed" and "smallest item was always first" in best["evidence"]
    assert _criticise(MINHEAP, "h", field="data", behaviour="sorted")["the items are kept in sorted order"]["result"] == "contradicted"


def test_a_wrong_attribute_or_an_impossible_drawing_is_caught():
    missing = _criticise(MINHEAP, "h", field="items")
    assert next(iter(missing.values()))["result"] == "contradicted"
    table = _criticise(MINHEAP, "h", field="data", view="table")["the items are kept in `.data`"]
    assert table["result"] == "contradicted" and "held a list" in table["evidence"]


# ----------------------------------------------------- the teacher and memory
def test_the_teacher_is_given_measurements_and_the_run_confirms_its_claim():
    ask = teacher_says()
    proposal = learning.propose(MINHEAP, trace_program(MINHEAP), asker=ask)
    assert "3 item(s) added at the end" in ask.asked[0] and "always in min-heap order: True" in ask.asked[0]
    assert proposal["savable"] and proposal["teacher"] == "test model" and proposal["cls"] == "MinHeap"
    assert proposal["card"]["view"] == "heap"              # a confirmed behaviour decides the drawing


def test_a_claim_the_run_contradicts_is_not_learned():
    proposal = learning.propose(MINHEAP, trace_program(MINHEAP), asker=teacher_says(name="sorted list", behaviour="sorted"))
    assert not proposal["savable"]
    assert any(c["result"] == "contradicted" for c in proposal["checks"])
    assert learning.save(proposal["id"]) == {"ok": False, "message": "A suggestion that the run contradicts cannot be saved."}
    assert learning.cards() == []


def test_what_was_learned_is_recognised_afterwards_without_any_model():
    proposal = learning.propose(MINHEAP, trace_program(MINHEAP), asker=teacher_says())
    assert learning.save(proposal["id"])["ok"]
    card = learning.cards()[0]
    assert (card["name"], card["view"], card["field"], card["taught_by"]) == ("min-heap", "heap", "data", "test model")

    def no_model(system, user):
        raise AssertionError("the model must not be asked for a structure that is already known")

    sheet = build_sheet(MINHEAP)
    assert sheet["unknown"] == [] and sheet["title"] == "Min-heap" and sheet["recognised"]
    assert sheet["how"][0] == "Push adds an item and moves it up past larger parents"
    assert [(s["name"], s["kind"], s["view"], s["field"]) for s in sheet["structures"]] == [("h", "min-heap", "heap", "data")]
    assert {v["name"]: v["role"] for v in sheet["variables"]}["h"] == "min-heap"
    assert sheet["learned_card"]["taught_by"] == "test model"
    assert learning.propose(MINHEAP, trace_program(MINHEAP), asker=no_model)["ok"] is False

    final = list(run_agent(code=MINHEAP, goal="explain", brain="offline", record=False))[-1]
    assert "`h` is a min-heap" in final["answer"]          # the rule-based agent names it in its explanation too


def test_a_card_carries_over_to_another_class_that_behaves_the_same():
    learning.save(learning.propose(MINHEAP, trace_program(MINHEAP), asker=teacher_says())["id"])
    sheet = build_sheet(BOX)                               # other class name, other attribute name
    assert sheet["unknown"] == []
    assert [(s["kind"], s["field"]) for s in sheet["structures"]] == [("min-heap", "stuff")]
    assert build_sheet(RECENT)["unknown"] != []            # different methods: still unknown


def test_the_rules_correct_a_cost_the_model_got_wrong():
    proposal = learning.propose(RECENT, trace_program(RECENT), asker=teacher_says(
        name="sorted buffer", field="scores", behaviour="none", complexity="add takes O(1) time"))
    assert proposal["savable"]
    assert "O(n)" in proposal["card"]["complexity"]
    assert any("pop(0)" in note for note in proposal["card"]["notes"])


def test_statements_about_ordering_that_the_run_did_not_confirm_are_dropped():
    loose = ["Adding is O(1)", "The bag is always sorted in the order items were added", "It is always in min-heap order"]
    unconfirmed = learning.propose(MINHEAP, trace_program(MINHEAP), asker=teacher_says(name="bag", behaviour="none", notes=loose))
    assert unconfirmed["card"]["notes"] == ["Adding is O(1)"]
    confirmed = learning.propose(MINHEAP, trace_program(MINHEAP), asker=teacher_says(
        notes=["Push is O(log n)", "The list is always in min-heap order", "The heap is always sorted"]))
    # heap order was seen in every settled state; sorted order was not - a heap is not a sorted list
    assert confirmed["card"]["notes"] == ["Push is O(log n)", "The list is always in min-heap order"]


def test_a_name_that_says_heap_is_put_to_the_test():
    proposal = learning.propose(MINHEAP, trace_program(MINHEAP), asker=teacher_says(behaviour="none"))
    assert proposal["card"]["behaviour"] == "priority" and proposal["card"]["view"] == "heap"
    assert any(c["result"] == "confirmed" and "best priority" in c["claim"] for c in proposal["checks"])


def test_a_plain_record_is_not_learned_and_bad_replies_are_handled():
    plain = learning.propose(MINHEAP, trace_program(MINHEAP), asker=teacher_says(is_data_structure=False))
    assert plain["ok"] and plain["structure"] is False
    garbled = learning.propose(MINHEAP, trace_program(MINHEAP), asker=lambda s, u: ("I think it is a heap", "test model"))
    assert garbled["ok"] is False and "expected form" in garbled["message"]
    assert learning.propose(POINT, trace_program(POINT), asker=teacher_says())["ok"] is False
    assert learning.propose(STACK, trace_program(STACK), asker=teacher_says())["ok"] is False   # already known


def test_forgetting_a_card_makes_the_structure_unknown_again():
    card = learning.save(learning.propose(MINHEAP, trace_program(MINHEAP), asker=teacher_says())["id"])["card"]
    assert learning.forget(card["id"]) and not learning.forget(card["id"])
    assert build_sheet(MINHEAP)["unknown"] != []


def test_the_api_runs_the_whole_cycle(monkeypatch):
    monkeypatch.setattr(learning, "ask", teacher_says())
    proposal = main.learn_propose(main.LearnRequest(code=MINHEAP))
    assert proposal["ok"] and proposal["savable"]
    assert main.learn_save(main.SaveRequest(id=proposal["id"]))["ok"]
    known = main.knowledge()
    assert {"A* search", "Stack", "Queue"} <= set(known["built_in"])
    assert [c["name"] for c in known["learned"]] == ["min-heap"]
    run = main.run_code(main.CodeRequest(code=MINHEAP))
    assert run["learned"]["MinHeap"]["view"] == "heap" and run["learned"]["MinHeap"]["card"] == known["learned"][0]["id"]
    assert main.knowledge_forget(known["learned"][0]["id"]) == {"ok": True}
    assert main.knowledge()["learned"] == []


def test_without_a_model_the_agent_says_so_instead_of_failing(monkeypatch):
    monkeypatch.setattr(learning, "teacher", lambda: None)
    reply = main.learn_propose(main.LearnRequest(code=MINHEAP))
    assert reply["ok"] is False and "No language model is set up" in reply["message"]


@pytest.mark.parametrize("states, expected", [
    ([(), ("1",), ("1", "2"), ("1",)], "lifo"),
    ([(), ("1",), ("1", "2"), ("2",)], "fifo"),
    ([(), ("1",), ("1", "2")], "none"),
    ([(), ("2",), ("2", "1"), ("1", "2"), ("1",)], "none"),   # rearranged on the way: not a plain stack
])
def test_the_order_of_leaving_is_read_from_the_states_of_the_list(states, expected):
    assert learning.observed(learning.profile(states)) == expected
