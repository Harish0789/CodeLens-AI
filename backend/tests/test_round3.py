"""Data structures recognised by shape, efficiency advice, and the agent's Optimize goal."""
import pytest

from app.agents import structures
from app.agents.runner import run_agent
from app.agents.sheet import build_sheet
from app.agents.workspace import Workspace, call_tool
from app.analyzer import optimize
from app.analyzer.static import analyze
from app.execution.trace import measure, trace_program

BST = '''class Node:
    def __init__(self, key):
        self.key = key
        self.left = None
        self.right = None

class BST:
    def __init__(self):
        self.root = None

    def insert(self, key):
        if self.root is None:
            self.root = Node(key)
            return
        cur = self.root
        while True:
            if key < cur.key:
                if cur.left is None:
                    cur.left = Node(key)
                    return
                cur = cur.left
            else:
                if cur.right is None:
                    cur.right = Node(key)
                    return
                cur = cur.right

tree = BST()
for k in [50, 30, 70, 20, 40, 60, 80, 35, 45, 65]:
    tree.insert(k)
'''

# deliberately unusual names: nothing here is called next, head, left or right
ODD_LIST = '''class Wagon:
    def __init__(self, cargo):
        self.cargo = cargo
        self.behind = None

engine = Wagon("coal")
last = engine
for load in ["iron", "wood", "salt", "corn", "wool", "tea"]:
    last.behind = Wagon(load)
    last = last.behind
'''

FAMILY = '''class Person:
    def __init__(self, name):
        self.name = name
        self.kids = []

root = Person("Asha")
ravi = Person("Ravi")
root.kids.append(ravi)
root.kids.append(Person("Mina"))
ravi.kids.append(Person("Tara"))
'''

FIB = '''def fib(n):
    if n < 2:
        return n
    return fib(n - 1) + fib(n - 2)

for i in range(15):
    print(fib(i), end=" ")
'''

BFS_WITH_LISTS = '''graph = {"A": ["B", "C"], "B": ["D"], "C": ["D"], "D": []}

def bfs(start):
    visited = []
    queue = [start]
    order = []
    while queue:
        node = queue.pop(0)
        if node not in visited:
            visited.append(node)
            order.append(node)
            for nxt in graph[node]:
                if nxt not in visited:
                    queue.append(nxt)
    return order

print(bfs("A"))
'''

ORDER_MATTERS = '''visited = []
for x in [3, 1, 3, 2, 1]:
    if x not in visited:
        visited.append(x)
print(visited)
'''


def final_vars(code):
    trace = trace_program(code)
    assert trace["status"] == "ok"
    return trace["final_vars"]


# ------------------------------------------------------------ data structures
def test_a_whole_tree_is_captured_not_only_its_first_levels():
    found = structures.find(final_vars(BST))
    assert [(s["name"], s["kind"], s["nodes"], s["height"]) for s in found] == \
        [("tree.root", "binary search tree", 10, 4)]
    facts = " ".join(found[0]["facts"])
    assert "In-order (left, node, right): 20, 30, 35, 40, 45, 50, 60, 65, 70, 80" in facts
    assert "Level by level: 50  |  30, 70  |  20, 40, 60, 80  |  35, 45, 65" in facts


def test_a_linked_list_is_recognised_whatever_its_attributes_are_called():
    found = structures.find(final_vars(ODD_LIST))
    assert len(found) == 1                       # `last` points into the same chain: not a second list
    chain = found[0]
    assert (chain["name"], chain["kind"], chain["nodes"]) == ("engine", "linked list", 7)
    assert chain["text"] == "coal → iron → wood → salt → corn → wool → tea → None"
    assert "linked through `.behind`" in chain["facts"][0]


def test_a_tree_with_a_list_of_children_and_a_dictionary_tree():
    family = structures.find(final_vars(FAMILY))[0]
    assert (family["name"], family["kind"], family["nodes"], family["height"]) == ("root", "tree", 4, 3)
    nested = {"tree": {"t": "dict", "id": 1, "len": 3, "r": "{...}", "entries": [
        [{"t": "str", "r": "'value'"}, {"t": "int", "r": "8"}],
        [{"t": "str", "r": "'left'"}, {"t": "NoneType", "r": "None"}],
        [{"t": "str", "r": "'right'"}, {"t": "NoneType", "r": "None"}]]}}
    assert structures.find(nested)[0]["kind"] == "binary tree"


def test_ordinary_values_are_not_mistaken_for_structures():
    plain = final_vars("class Point:\n    def __init__(self):\n        self.x = 1\n        self.y = 2\n"
                       "p = Point()\nnums = [1, 2, 3]\nstock = {'pens': ['red', 'blue'], 'ink': ['black']}\n")
    assert structures.find(plain) == []          # a dictionary of lists is a graph only if the lists name its keys


MANUAL_TREE = '''class Node:
    def __init__(self, data):
        self.left = None
        self.right = None
        self.data = data

root = Node(1)
root.left = Node(2)
root.right = Node(3)
root.left.left = Node(4)
'''

GRAPH_CLASS = '''from collections import defaultdict

class Graph:
    def __init__(self, directed=False):
        self._graph = defaultdict(set)
        self._directed = directed

    def add_edge(self, node1, node2):
        self._graph[node1].add(node2)
        if not self._directed:
            self._graph[node2].add(node1)

    def find_path(self, start, end, path=None):
        if path is None:
            path = []
        path = path + [start]
        if start == end:
            return path
        if start not in self._graph:
            return None
        for node in self._graph[start]:
            if node not in path:
                new_path = self.find_path(node, end, path)
                if new_path:
                    return new_path
        return None

g = Graph(directed=False)
g.add_edge('A', 'B')
g.add_edge('B', 'C')
print(g.find_path('A', 'C'))
'''


def test_a_tree_built_by_hand_gets_a_short_sheet_without_constructor_noise():
    sheet = build_sheet(MANUAL_TREE)
    table = sheet["table"]
    assert sheet["title"] == "Binary tree" and table["mode"] == "steps"
    assert [c["name"] for c in table["columns"]] == ["root"]            # no `self`, no `data` from __init__
    assert [row["actions"][0]["text"] for row in table["rows"]] == [      # the learner's own four lines
        "root = Node(left=None, right=None, data=1)",
        "root.left = Node(left=None, right=None, data=2)",
        "root.right = Node(left=None, right=None, data=3)",
        "root.left.left = Node(left=None, right=None, data=4)"]
    assert [(s["name"], s["kind"], s["nodes"]) for s in structures.find(final_vars(MANUAL_TREE))] == \
        [("root", "binary tree", 4)]


def test_a_node_under_construction_is_not_taken_for_a_linked_list():
    half_built = {"t": "object", "cls": "Node", "id": 1, "r": "Node(left=None)",
                  "attrs": {"left": {"t": "NoneType", "r": "None"}}}
    assert structures.shape_of(half_built)["kind"] == "binary"


def test_a_graph_kept_inside_an_object_is_found_and_described():
    sheet = build_sheet(GRAPH_CLASS)
    assert sheet["title"] == "Graph (adjacency list)"
    found = sheet["structures"]
    assert [(s["name"], s["kind"]) for s in found] == [("g._graph", "graph")]
    assert found[0]["facts"][0].startswith("3 node(s) and 2 edge(s)")
    assert "undirected" in found[0]["facts"][1]
    table = sheet["table"]
    assert table["mode"] == "calls"                                      # find_path calls itself through self
    calls = [row["cells"]["call"]["value"]["r"] for row in table["rows"]]
    assert calls[:2] == ["add_edge(node1='A', node2='B')", "add_edge(node1='B', node2='C')"]
    assert all("self=" not in call and "__init__" not in call for call in calls)
    assert table["rows"][-1]["cells"]["returns"]["value"]["r"] == "['A', 'B', 'C']"


def test_directed_weighted_and_grid_structures():
    directed = structures.find(final_vars("roads = {'A': [('B', 4)], 'B': [('C', 1)], 'C': []}\n"))[0]
    assert directed["kind"] == "weighted graph" and "directed" in directed["facts"][1]
    grid = structures.find(final_vars("board = [[1, 2, 3], [4, 5, 6]]\n"))[0]
    assert (grid["kind"], grid["text"]) == ("grid", "grid of 2 rows × 3 columns")


def test_objects_linked_in_a_loop_are_a_graph_not_a_tree():
    code = ("class City:\n    def __init__(self, name):\n        self.name = name\n        self.roads = []\n"
            "a, b, c = City('A'), City('B'), City('C')\n"
            "a.roads.append(b)\nb.roads.append(c)\nc.roads.append(a)\n")
    found = structures.find(final_vars(code))
    assert found[0]["kind"] == "graph of objects" and found[0]["nodes"] == 3


def test_text_of_an_object_stays_readable():
    value = final_vars(BST)["tree"]
    assert value["r"] == "BST(root=Node(…))"
    assert value["attrs"]["root"]["r"] == "Node(key=50, left=Node(…), right=Node(…))"


def test_study_sheet_of_a_tree_program_draws_the_tree_and_explains_the_calls():
    sheet = build_sheet(BST)
    assert sheet["title"] == "Binary search tree" and sheet["recognised"]
    assert [(s["name"], s["kind"]) for s in sheet["structures"]] == [("tree.root", "binary search tree")]
    assert {v["name"]: v["role"] for v in sheet["variables"]}["tree"] == "binary search tree"
    second = sheet["table"]["rows"][2]["actions"][0]      # the pass that inserts 30
    assert second["text"] == "tree.insert(30)"
    inside = [s["text"] for s in second["sub"]]
    assert "30 < 50 → True" in inside                      # the comparison made inside the call, with real keys
    assert "cur.left is None → True" in inside             # an empty link keeps its name
    assert inside[-1] == "cur.left = Node(key=30, left=None, right=None)"
    assert any("binary search tree" in note for note in sheet["notes"])


# ----------------------------------------------------------- efficiency advice
def test_costly_constructs_are_found_with_their_cost_before_and_after():
    found = {f.id: f for f in optimize.suggest(BFS_WITH_LISTS)}
    assert set(found) == {"pop_front", "list_membership"}
    assert found["pop_front"].line == 8 and "deque" in found["pop_front"].change
    assert found["list_membership"].now.startswith("O(n) per test")
    assert found["list_membership"].better.startswith("O(1) per test")
    assert analyze(BFS_WITH_LISTS)["optimizations"][0]["auto"] is True


@pytest.mark.parametrize("code, finding", [
    (FIB, "memoize"),
    ("n = 97\nprime = n > 1\nfor d in range(2, n):\n    if n % d == 0:\n        prime = False\n        break\nprint(prime)\n", "sqrt_bound"),
    ("out = []\nfor x in range(5):\n    out = out + [x * x]\nprint(out)\n", "list_concat"),
])
def test_a_rewrite_keeps_the_output_and_does_less_work(code, finding):
    advice = next(f for f in optimize.suggest(code) if f.id == finding)
    faster = advice.rewrite(code)
    before, after = measure(code), measure(faster)
    assert after["status"] == "ok" and after["stdout"] == before["stdout"]
    assert after["lines"] <= before["lines"]
    if finding != "list_concat":
        assert after["lines"] < before["lines"] / 3


def test_no_rewrite_is_offered_when_the_order_of_the_list_is_used():
    advice = optimize.suggest(ORDER_MATTERS)
    assert [f.id for f in advice] == ["list_membership"]
    assert advice[0].rewrite is None and "second variable" in advice[0].change


@pytest.mark.parametrize("code, finding", [
    ("pq = [(0, 'A')]\nwhile pq:\n    pq.sort()\n    cost, node = pq.pop(0)\n    print(node)\n", "sorted_queue"),
    ("marks = [70, 85, 90]\nfor m in marks:\n    if m > sum(marks) / 3:\n        print(m)\n", "hoist"),
    ("words = ['a', 'b', 'a']\nfor w in words:\n    print(w, words.count(w))\n", "count_in_loop"),
    ("nums = [2, 7, 11, 15]\nfor i in range(len(nums)):\n    for j in range(i + 1, len(nums)):\n"
     "        if nums[i] + nums[j] == 9:\n            print(i, j)\n", "pair_loop"),
    ("def fact(n):\n    if n <= 1:\n        return 1\n    return n * fact(n - 1)\nprint(fact(5))\n", "recursion_to_loop"),
])
def test_advice_that_is_left_to_the_learner(code, finding):
    advice = optimize.suggest(code)
    assert [f.id for f in advice] == [finding] and advice[0].rewrite is None


def test_an_efficient_program_gets_no_advice():
    assert optimize.suggest("total = 0\nfor i in range(10):\n    total += i\nprint(total)\n") == []
    assert analyze("total = 0\nfor i in range(10):\n    total += i\nprint(total)\n")["optimizations"] == []


def test_list_membership_and_front_removal_count_towards_the_estimate():
    slow = analyze(BFS_WITH_LISTS)["complexity"]
    fixed = BFS_WITH_LISTS.replace("visited = []", "visited = set()").replace("visited.append", "visited.add")
    assert analyze(fixed)["complexity"]["time_rank"] < slow["time_rank"]
    assert any("scans the list `visited`" in reason for reason in slow["time_reasons"])


# ------------------------------------------------------- the agent's new goal
def test_the_speedup_tool_is_a_goal_test_not_a_formality():
    ws = Workspace(code=FIB)
    memo = "from functools import lru_cache\n\n@lru_cache(maxsize=None)\n" + FIB
    ok, summary, data = call_tool(ws, "test_speedup", {"code": memo, "explanation": "memoise"})
    assert ok and data["passed"] and summary.startswith("PASS - same output")
    assert data["candidate"]["lines_executed"] < data["original"]["lines_executed"] / 10
    assert ws.speedup["verified"] and ws.speedup["after"]["time"] == "O(n)"

    wrong = FIB.replace("fib(n - 1) + fib(n - 2)", "fib(n - 1)")      # faster, but a different program
    _, summary, data = call_tool(ws, "test_speedup", {"code": wrong, "explanation": "drop a call"})
    assert not data["passed"] and "output changed" in summary
    broken = FIB.replace("return n\n", "return m\n")
    _, summary, data = call_tool(ws, "test_speedup", {"code": broken, "explanation": "typo"})
    assert not data["passed"] and "NameError" in summary
    assert ws.speedup["code"] == memo                                  # the verified version is still the one kept


def run(code, goal="optimize", question=""):
    events = list(run_agent(code=code, goal=goal, question=question, brain="offline", record=False))
    return events, events[-1]


def test_optimize_goal_rewrites_tests_and_reports_the_measurements():
    events, final = run(FIB)
    assert final["type"] == "final" and final["goal"] == "optimize"
    tools = [e["tool"] for e in events if e["type"] == "tool_call"]
    assert tools == ["analyze_code", "run_program", "test_speedup", "analyze_code"]
    best = final["optimization"]
    assert best["verified"] and "@lru_cache" in best["code"]
    assert best["before"]["time"] == "O(2ⁿ)" and best["after"]["time"] == "O(n)"
    assert best["after"]["calls"] < best["before"]["calls"] / 50
    assert "exactly the same output" in final["answer"] and "O(2ⁿ) → O(n)" in final["answer"]
    assert final["fix"] is None and final["verified"] is False       # nothing was broken, so nothing was "fixed"


def test_optimize_applies_several_changes_one_verified_step_at_a_time():
    events, final = run(BFS_WITH_LISTS)
    verdicts = [e["data"]["passed"] for e in events if e["type"] == "tool_result" and e["tool"] == "test_speedup"]
    assert verdicts == [True, True]
    code = final["optimization"]["code"]
    assert "deque([start])" in code and "queue.popleft()" in code and "visited = set()" in code
    assert "Line 8" in final["answer"] and "Line 9" in final["answer"]   # line numbers of the learner's own code


def test_optimize_keeps_nothing_when_nothing_is_safe_and_says_so():
    _, final = run(ORDER_MATTERS)
    assert final["optimization"] is None
    assert "Nothing I could safely rewrite" in final["answer"] and "What you can change" in final["answer"]
    _, clean = run("total = 0\nfor i in range(10):\n    total += i\nprint(total)\n")
    assert clean["optimization"] is None and "as efficient as its algorithm allows" in clean["answer"]


def test_a_broken_program_is_repaired_before_anyone_tries_to_speed_it_up():
    _, final = run("nums = [1, 2, 3]\nprint(nums[3])\n")
    assert final["goal"] == "debug" and final["verified"]


def test_asking_how_to_improve_starts_the_optimizer_and_asking_what_it_is_does_not():
    _, improve = run(FIB, goal="ask", question="how can I improve the time complexity?")
    assert improve["goal"] == "optimize" and improve["optimization"]["verified"]
    _, describe = run(FIB, goal="ask", question="what is the time complexity?")
    assert describe["goal"] == "ask" and "O(2ⁿ)" in describe["answer"]
    assert "What could make it faster" in describe["answer"]


def test_explanation_names_the_structure_a_program_builds():
    _, final = run(BST, goal="explain")
    assert "builds a binary search tree" in final["answer"]
    assert "### Data structures at the end of the run" in final["answer"]


USER_TREE = '''class TreeNode:
    def __init__(self, data):
        self.data = data
        self.children = []

    def add_child(self, child_node):
        self.children.append(child_node)

root = TreeNode("Root")
child1 = TreeNode("Child 1")
child2 = TreeNode("Child 2")
root.add_child(child1)
root.add_child(child2)
'''


def test_a_program_without_loops_is_tabulated_by_its_own_lines_with_calls_folded_in():
    sheet = build_sheet(USER_TREE)
    table = sheet["table"]
    assert sheet["title"] == "Tree" and table["mode"] == "steps"
    assert [row["code"] for row in table["rows"]] == [
        'root = TreeNode("Root")', 'child1 = TreeNode("Child 1")', 'child2 = TreeNode("Child 2")',
        "root.add_child(child1)", "root.add_child(child2)"]
    assert [c["name"] for c in table["columns"]] == ["root"]          # child1 / child2 are nodes of root's tree
    last = table["rows"][-1]["actions"][0]
    assert [s["text"] for s in last["sub"]] == ["self.children.append(child_node)"]   # what the call did, under it
    roles = {v["name"]: (v["role"], v["meaning"]) for v in sheet["variables"]}
    assert roles["root"][0] == "tree"
    assert roles["child1"] == ("node", "one node of the tree that `root` holds")
    assert sheet["inputs"] == [] and sheet["fixed"] == []             # the page shows the drawing in that place
    assert "every executed line" not in table["caption"]
    every = build_sheet(USER_TREE, rows="steps")["table"]             # the detailed view is still one choice away
    assert len(every["rows"]) > len(table["rows"])


def test_starting_values_are_listed_for_a_program_that_reads_no_input():
    sheet = build_sheet("nums = [5, 2, 9]\nlimit = 4\ntotal = 0\nfor n in nums:\n    if n > limit:\n        total += n\nprint(total)\n")
    assert [(v["name"], v["value"]) for v in sheet["starting"]] == [("nums", "[5, 2, 9]"), ("limit", "4"), ("total", "0")]


def test_the_engine_reports_its_api_level():
    from app import main
    assert main.health()["api"] >= 6
