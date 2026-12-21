"""Concept knowledge for study sheets: classic algorithms and the meaning of variable names.

When a program is recognised as one of the algorithms students meet in an
introductory programming or AI course, the study sheet can say *what the idea
is* and *what to remember*, not only what each line did.  Recognition looks at
the structure of the code (which data structure it pops from, what goes into
the priority, how the recursion is shaped) and uses names only as a tie-break.
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field

from ..analyzer.source import SourceIndex


@dataclass(frozen=True)
class Card:
    key: str
    name: str
    idea: str
    how: tuple[str, ...]
    notes: tuple[str, ...]
    hints: dict = field(default_factory=dict)  # variable-name pattern -> meaning in this algorithm
    complexity: str = ""                       # the textbook result, when the notes do not already give it


CARDS: dict[str, Card] = {c.key: c for c in [
    Card("astar", "A* search",
         "A* always expands the node with the smallest f = g + h.",
         ("For every node it keeps g, the real cost from the start to that node, and h, an estimate of the cost from that node to the goal.",
          "f = g + h is the estimated cost of the cheapest route that goes through the node.",
          "The priority queue hands back the node with the smallest f; its neighbours are examined next.",
          "When a cheaper way to reach a neighbour is found, its cost and parent are updated and it is pushed onto the queue.",
          "When the goal comes out of the queue, the parent links are followed backwards to rebuild the path."),
         ("A* finds the cheapest path if the heuristic never overestimates the true remaining cost (an admissible heuristic).",
          "If h is 0 for every node, A* behaves exactly like uniform-cost search.",
          "The more accurate h is, the fewer nodes A* has to expand.",
          "A node can be pushed more than once: a better route to it may be found later."),
         {r"^(pq|open|open_list|frontier|heap|queue)$": "priority queue of (f, g, node); the smallest f comes out first",
          r"new_cost|new_g|tentative": "cost of reaching the neighbour through the current node (g + edge cost)",
          r"^g$|g_cost|^cost$": "g: real cost from the start to this node",
          r"^h$|heur": "h: estimated cost from a node to the goal",
          r"^f$|prior": "f = g + h: total estimated cost, used to order the queue",
          r"parent|came_from|prev": "where each node was reached from (used to rebuild the path)",
          r"cost_so_far|g_score|dist": "best known cost g to each node"},
         complexity='With a binary heap the worst case is O(E log V) for V nodes and E edges; a good heuristic makes it far faster in practice.'),
    Card("ucs", "Uniform-cost search",
         "Always expand the node that is cheapest to reach from the start.",
         ("The priority queue is ordered by path cost: the total of the edge costs from the start.",
          "The cheapest node is popped; each neighbour is pushed with that cost plus the cost of the connecting edge.",
          "The first time the goal is popped, its cost is the minimum possible."),
         ("It needs edge costs that are not negative.",
          "It is A* with h = 0. When all edges cost the same it explores like breadth-first search.",
          "A node may be in the queue several times; the cheapest copy is popped first and later copies are skipped."),
         {r"^(pq|open|frontier|heap|queue)$": "priority queue ordered by path cost; the cheapest comes out first",
          r"cost|dist": "total cost of the path from the start"},
         complexity='With a binary heap the running time is O(E log V) for V nodes and E edges.'),
    Card("greedy", "Greedy best-first search",
         "Always expand the node that looks closest to the goal (smallest h).",
         ("Each node has a heuristic value h: an estimate of how far it is from the goal.",
          "The priority queue is ordered by h alone, so the search runs towards whatever looks nearest.",
          "The cost already paid to reach a node is ignored."),
         ("It is fast, but the path it finds is not guaranteed to be the cheapest.",
          "Adding the cost so far to the priority (f = g + h) turns it into A*."),
         complexity='The queue operations cost O(E log V) in the worst case.'),
    Card("bfs", "Breadth-first search (BFS)",
         "Explore level by level: everything one step away, then two steps away, and so on.",
         ("The start node goes into a queue and is marked as visited.",
          "The node at the front of the queue is taken out and processed.",
          "Each neighbour that has not been visited is marked and added to the back of the queue.",
          "This repeats until the queue is empty."),
         ("A queue is first in, first out - that is what produces the level-by-level order.",
          "In an unweighted graph BFS reaches every node by a path with the fewest edges.",
          "Marking a node when it is added (not when it is removed) stops it being queued twice.",
          "Time is O(V + E): every node and every edge is handled once."),
         {r"queue|frontier|^q$": "queue (first in, first out) of nodes waiting to be explored",
          r"visit|seen|explored": "nodes already discovered, so none is queued twice",
          r"order|result|path": "the order in which nodes were visited"}),
    Card("dfs", "Depth-first search (DFS)",
         "Go as deep as possible along one branch before backing up.",
         ("A stack (or the call stack, in the recursive form) remembers where to come back to.",
          "The most recently discovered node is explored first.",
          "When a node has no unvisited neighbours, the search backs up to the previous node."),
         ("A stack is last in, first out - that is what makes the search go deep first.",
          "DFS does not find shortest paths; it finds *a* path.",
          "The visiting order depends on the order in which neighbours are listed.",
          "Time is O(V + E)."),
         {r"stack": "stack (last in, first out) of nodes to explore", r"visit|seen": "nodes already visited"}),
    Card("hill", "Hill climbing",
         "Keep moving to the best neighbouring state; stop when no neighbour is better.",
         ("The current state is scored with a heuristic.",
          "Every neighbouring state (one small change away) is generated and scored.",
          "If the best neighbour scores better than the current state, it becomes the current state.",
          "If no neighbour is better, the search stops."),
         ("It can stop at a local maximum: a state better than all its neighbours that is still not the goal.",
          "It never goes back, so the result depends on the starting state.",
          "Flat regions (plateaus), where neighbours score the same, also stop it."),
         {r"best_h|best_score|best_val": "the best score among the neighbours tried so far",
          r"current_h|cur_h|current_score": "the score of the current state",
          r"^h$|score|heur": "the heuristic score of the state being tried",
          r"best_state|best_neigh": "the best neighbouring state found so far",
          r"neigh|successor": "a state one small change away from the current one",
          r"^(current|state|cur)$": "the state the search is standing on"},
         complexity='Each step scores every neighbour of the current state; how many steps are needed depends on the problem.'),
    Card("forward", "Forward chaining",
         "Start from the known facts and keep applying rules until nothing new can be added.",
         ("A rule fires when all of its premises are already known facts.",
          "Its conclusion is then added to the set of facts.",
          "The rules are checked again, because the new fact may make other rules fire.",
          "The process stops when a complete pass over the rules adds nothing."),
         ("It is data-driven: it works forwards from what is known, not backwards from the goal.",
          "The goal can be derived exactly when it is in the final set of facts.",
          "The order of the rules affects how many passes are needed, not the final result."),
         {r"fact|known|kb": "everything known to be true so far",
          r"rule": "the IF-THEN rules: (premises, conclusion)",
          r"premise|antecedent|condition": "what must already be known for the rule to fire",
          r"conclusion|consequent": "the new fact a rule adds when it fires",
          r"changed|added|progress": "did this pass add a new fact? If not, the loop stops",
          r"goal|query|target": "the fact we want to derive"},
         complexity='Every pass checks every rule, and at most one pass is needed per new fact.'),
    Card("bubble", "Bubble sort",
         "Repeatedly swap neighbouring items that are in the wrong order.",
         ("One pass compares each pair of neighbours from left to right and swaps them if needed.",
          "After a pass the largest remaining item has moved to its final place at the end.",
          "The passes repeat on the part that is still unsorted."),
         ("It makes about n²/2 comparisons: O(n²).",
          "After pass k the last k items are already in place, so the inner loop can stop earlier each time.",
          "If a whole pass makes no swap, the list is sorted and the algorithm can stop.")),
    Card("selection", "Selection sort",
         "Find the smallest remaining item and put it at the front of the unsorted part.",
         ("The list is treated as a sorted part on the left and an unsorted part on the right.",
          "The inner loop scans the unsorted part for its smallest item.",
          "That item is swapped into the first unsorted position."),
         ("It always makes about n²/2 comparisons: O(n²), even if the list is already sorted.",
          "It makes at most n - 1 swaps.")),
    Card("insertion", "Insertion sort",
         "Take the next item and insert it where it belongs in the sorted part to its left.",
         ("Items to the left of the current position are already in order.",
          "Larger items are shifted one place to the right to make room.",
          "The current item is dropped into the gap."),
         ("Worst case O(n²); on a nearly sorted list it is close to O(n).",
          "It is stable: equal items keep their original order.")),
    Card("binary", "Binary search",
         "Compare with the middle item and throw away the half that cannot contain the target.",
         ("The search range is tracked by a low and a high position.",
          "The middle position is computed and its item compared with the target.",
          "Depending on the comparison, low or high moves past the middle.",
          "The range halves each time until the item is found or the range is empty."),
         ("The data must be sorted.",
          "At most about log₂ n steps are needed: O(log n).",
          "The classic mistakes are in the updates: low = mid + 1 and high = mid - 1."),
         {r"^(lo|low|left|l|start)$": "left end of the part still being searched",
          r"^(hi|high|right|r|end)$": "right end of the part still being searched",
          r"^(mid|middle|m)$": "the middle position, whose item is compared with the target",
          r"target|key|^x$|item$": "the value being searched for"}),
    Card("linear", "Linear search",
         "Check the items one after another until the target is found.",
         ("Each item is compared with the target in turn.", "The search stops at the first match."),
         ("It works on unsorted data.", "In the worst case every item is checked: O(n).")),
    Card("factorial_loop", "Factorial with a loop",
         "Multiply a running product by 1, 2, 3 ... up to n.",
         ("The product starts at 1.", "Each pass of the loop multiplies it by the next number.",
          "After the last pass it holds n!."),
         ("The product must start at 1, not 0: 0 times anything stays 0.",
          "range(1, n + 1) is needed to include n itself."),
         {r"^(n|num|number)$": "the number whose factorial is wanted"},
         complexity='One multiplication per number: O(n) time and O(1) extra memory.'),
    Card("factorial_rec", "Factorial with recursion",
         "n! = n × (n - 1)!, and the smallest case is answered directly.",
         ("Each call waits for the answer of a smaller call.",
          "The base case returns without calling again.",
          "The waiting calls then finish in reverse order, each multiplying by its own n."),
         ("Without a base case the calls never stop (RecursionError).",
          "The call stack grows to depth n."),
         {r"^(n|num|number)$": "the number whose factorial this call must return"},
         complexity='n calls are made: O(n) time and O(n) memory for the call stack.'),
    Card("fib_loop", "Fibonacci numbers with a loop",
         "Each number is the sum of the two before it.",
         ("Two variables hold the last two numbers.",
          "Each pass moves them one place along: (a, b) becomes (b, a + b)."),
         ("The tuple assignment updates both variables from their old values in one step.",),
         {r"^(n|num|count|terms)$": "how many Fibonacci numbers are wanted",
          r"^(a|prev|first)$": "the current Fibonacci number", r"^(b|curr|second|nxt)$": "the one after it"},
         complexity='One addition per number: O(n) time and O(1) extra memory.'),
    Card("fib_rec", "Fibonacci numbers with recursion",
         "fib(n) = fib(n - 1) + fib(n - 2).",
         ("Each call makes two smaller calls and adds their results.",
          "The base cases (n = 0 and n = 1) return directly."),
         ("The same values are recomputed many times, so the number of calls grows exponentially.",
          "Remembering results already computed (memoisation) makes it linear."),
         {r"^(n|num)$": "which Fibonacci number this call must return"}),
    Card("gcd", "Greatest common divisor (Euclid)",
         "Replace (a, b) by (b, a mod b) until b is 0; a is then the answer.",
         ("gcd(a, b) is the same as gcd(b, a mod b).", "The remainder gets smaller every step, so the loop must end."),
         ("It needs only about log(min(a, b)) steps.",),
         {r"^(a|x|m)$": "takes the old b on every pass; when the loop ends it holds the answer",
          r"^(b|y|n)$": "the remainder a mod b; the loop stops when it reaches 0"}),
    Card("prime", "Prime test by trial division",
         "Try dividing by each candidate; a number with no divisor is prime.",
         ("Candidates start at 2.", "If any candidate divides the number exactly, it is not prime."),
         ("It is enough to test candidates up to the square root of the number.", "1 is not a prime number."),
         {r"^(n|num|number)$": "the number being tested"},
         complexity='Testing up to the square root needs about √n divisions; testing every smaller number needs n.'),
    Card("linked_list", "Linked list",
         "Each node holds one value and a pointer to the next node; the list is reached through its first node.",
         ("A node is a small object: the data, and a link to the node after it.",
          "The list itself only remembers the first node (the head); the last node's link is None.",
          "To visit the items you start at the head and follow the links one by one.",
          "Adding or removing a node only changes a link or two - nothing is shifted along as in an array."),
         ("Reaching the k-th item means following k links: O(n), where an array needs O(1).",
          "Inserting or deleting at a known position is O(1); at the end it is O(n) unless a tail pointer is kept.",
          "Losing the only pointer to a node loses everything after it - update links in the right order.",
          "Always handle the empty list (head is None) and the single-node list."),
         {r"^(head|first|start)$": "the first node; the whole list is reached from here",
          r"^(tail|last|end)$": "the last node, whose link is None",
          r"^(cur|curr|current|temp|tmp|ptr|p|node|walker|runner)$": "a pointer that walks along the list, one node per step",
          r"^(prev|previous|before)$": "the node just behind the walking pointer",
          r"^(nxt|next_node|after|following)$": "the node just ahead, saved before a link is changed",
          r"^(new|new_node|newnode|n)$": "the node being added"},
         complexity='Walking the list is O(n). Inserting at the head is O(1).'),
    Card("bst", "Binary search tree",
         "Smaller keys go into the left subtree, larger keys into the right - so every search can drop half the tree.",
         ("Every node holds a key and two links: a left child and a right child.",
          "To insert, start at the root and compare: go left if the new key is smaller, right if it is larger.",
          "When the side you need is empty, the new node is attached there.",
          "Searching follows exactly the same path, one comparison per level.",
          "Visiting left subtree, node, right subtree (in-order) lists the keys in sorted order."),
         ("Insert and search take one step per level: O(h), where h is the height of the tree.",
          "A balanced tree has height about log₂ n; keys inserted in sorted order give a chain of height n.",
          "The shape depends on the order of insertion, not only on the keys.",
          "In-order = sorted order; pre-order (node first) copies the tree; post-order (node last) deletes it safely."),
         {r"^(root|tree|bst)$": "the top node; every other node is reached from it",
          r"^(cur|curr|current|node|temp|tmp|ptr|p)$": "the node being looked at while walking down the tree",
          r"^(key|val|value|data|x|k|item|target)$": "the key being inserted or looked for",
          r"^(parent|par)$": "the node one level above the current one"},
         complexity='Insert / search: O(h) - about log n when balanced, n in the worst case. A full traversal is O(n).'),
    Card("binary_tree", "Binary tree",
         "Every node has at most two children, a left one and a right one.",
         ("The tree is reached through its root; a node without children is a leaf.",
          "A traversal visits every node once; the three depth-first orders differ in when the node itself is handled.",
          "Pre-order: node, left, right.  In-order: left, node, right.  Post-order: left, right, node.",
          "Level-order visits the tree row by row and needs a queue instead of recursion."),
         ("A recursive traversal uses the call stack: its depth is the height of the tree.",
          "The height is the number of levels on the longest path from the root to a leaf.",
          "Each node is visited once, so every traversal is O(n)."),
         {r"^(root|tree)$": "the top node; every other node is reached from it",
          r"^(cur|curr|current|node|temp|tmp|ptr|p)$": "the node being visited"},
         complexity='Any traversal visits each node once: O(n) time, O(h) memory for the recursion.'),
    Card("general_tree", "Tree",
         "Every node keeps a collection of its children; a node with none is a leaf.",
         ("The tree is reached through its root.",
          "Work on a tree is naturally recursive: do something for the node, then the same for each child.",
          "The depth of a node is the number of links from the root down to it."),
         ("Visiting every node once is O(n).",
          "Recursion depth equals the height of the tree."),
         {r"^(root|tree)$": "the top node; every other node is reached from it",
          r"^(child|c|kid|sub)$": "one child of the node being handled"},
         complexity='A full traversal is O(n) time and O(h) memory for the recursion.'),
]}

CARDS["graph_adj"] = Card(
    "graph_adj", "Graph (adjacency list)",
    "A graph is stored as a table: for every node, the collection of nodes it is connected to.",
    ("Each key of the dictionary is a node; its value holds that node's neighbours.",
     "Adding an edge A–B puts B among A's neighbours; in an undirected graph A is also put among B's.",
     "To explore the graph you repeatedly take a node and look up its neighbours.",
     "A record of the nodes already visited stops the search going round in circles."),
    ("Looking up the neighbours of a node is O(1); listing every edge is O(V + E).",
     "An undirected edge is stored twice, once from each end.",
     "A set of neighbours ignores duplicates and has no order; a list keeps the order in which edges were added.",
     "Depth-first search follows one neighbour as far as it goes; breadth-first search visits all neighbours first."),
    {r"graph|adj|edges|^g$|network": "the adjacency list: each node with the nodes it connects to",
     r"^(path|route)$": "the nodes on the route found so far, in order",
     r"visit|seen": "nodes already explored, so they are not explored again",
     r"^(start|source|src)$": "where the search begins", r"^(end|goal|target|dest)$": "the node to reach",
     r"^(node|cur|current|u|v|vertex)$": "the node being looked at"},
    complexity='Visiting every node and edge once costs O(V + E).')

CARDS["stack"] = Card(
    "stack", "Stack",
    "Last in, first out: the item put on most recently is the first one taken off.",
    ("Think of a pile of plates: you add a plate on top and you take a plate from the top.",
     "push puts a new item on the top.",
     "pop takes the top item off and gives it back; peek looks at it without removing it.",
     "Only the top can be reached - to get at an item lower down, everything above it must come off first."),
    ("push, pop and peek each take one step: O(1).",
     "Popping from an empty stack is an error, so check is-empty first.",
     "A Python list (or deque) is a ready-made stack: append() is push and pop() is pop.",
     "Stacks are used for undo, for matching brackets, for depth-first search - and Python itself keeps "
     "function calls on a stack."),
    {r"^(stack|st|s)$": "the stack: items go on and come off at the same end",
     r"^(top)$": "the item that would come off next",
     r"^(item|x|value|val|data|elem)$": "the value being pushed"},
    complexity='push / pop / peek: O(1) each.')
CARDS["queue"] = Card(
    "queue", "Queue",
    "First in, first out: items leave in the order in which they arrived.",
    ("Think of a line at a counter: you join at the back and you are served from the front.",
     "enqueue (join) adds a new item at the back.",
     "dequeue (serve) removes the item at the front and gives it back.",
     "Items in the middle wait their turn; nothing overtakes."),
    ("With collections.deque both ends work in one step: append() at the back, popleft() at the front - O(1).",
     "With a plain list, pop(0) has to move every remaining item forward: O(n) for each removal.",
     "Removing from an empty queue is an error, so check for empty first.",
     "Queues are used for breadth-first search, for scheduling, and wherever work must be handled in order "
     "of arrival."),
    {r"^(queue|q|line)$": "the queue: items join at the back and leave from the front",
     r"^(front|head)$": "the item that leaves next", r"^(rear|back|tail)$": "where new items join",
     r"^(item|x|value|val|data|elem|name)$": "the value joining the queue"},
    complexity='enqueue and dequeue are O(1) with a deque; dequeue is O(n) with pop(0) on a list.')

# The card for a data structure that the program was seen to build (see structures.summarise).
STRUCTURE_CARDS = {"linked list": "linked_list", "doubly linked list": "linked_list",
                   "circular linked list": "linked_list", "circular doubly linked list": "linked_list",
                   "binary search tree": "bst", "binary tree": "binary_tree", "tree": "general_tree",
                   "graph": "graph_adj", "weighted graph": "graph_adj"}


def card_for_structure(kind: str) -> Card | None:
    key = STRUCTURE_CARDS.get(kind)
    return CARDS[key] if key else None

# Meanings of common variable names, used when no algorithm-specific hint applies.
# A meaning is only offered when the value has a fitting type, so that `left`
# holding a piece of text is not described as "the left end of the range".
NUMBER = {"int", "float"}
SEQUENCE = {"list", "deque", "tuple"}
NAME_HINTS: list[tuple[str, str, set | None]] = [
    (r"^facts$", "everything known to be true so far", {"set", "list"}),
    (r"^rules$", "the IF-THEN rules", {"list", "dict"}),
    (r"^(graph|adj|adjacency|edges|tree)$", "the map: each node with the nodes it connects to", {"dict", "list"}),
    (r"heur", "estimated cost from each node to the goal", {"dict", "int", "float"}),
    (r"^(start|source|src|root|begin)$", "where the search begins", None),
    (r"^(goal|target|dest|destination)$", "what is being looked for", None),
    (r"visit|seen|explored|closed", "items already handled, so they are not processed twice", {"set", "list", "dict"}),
    (r"parent|came_from|prev|pred", "where each item was reached from", {"dict"}),
    (r"^(pq|heap|open|frontier)$", "items waiting to be processed, best first", SEQUENCE),
    (r"queue|^q$", "items waiting to be processed, in arrival order", SEQUENCE),
    (r"stack", "items waiting to be processed, newest first", SEQUENCE),
    (r"path|route", "the route that was found", SEQUENCE),
    (r"neigh|adjacent|child|succ", "an item directly connected to the current one", None),
    (r"^(node|current|curr|cur|state|vertex)$", "the item being processed right now", None),
    (r"^(u|v)$", "one end of an edge", {"str", "int"}),
    (r"weight|^w$", "cost of one edge", NUMBER),
    (r"cost|dist", "cost of the path so far", NUMBER | {"dict"}),
    (r"^(total|sum|acc)$", "running total", NUMBER),
    (r"count|cnt|freq", "how many have been counted so far", NUMBER | {"dict"}),
    (r"^(i|j|k|idx|index|pos)$", "position counter", {"int"}),
    (r"^(n|m|size|length)$", "how many items there are", {"int"}),
    (r"^(mid|middle)$", "middle position of the current range", {"int"}),
    (r"^(lo|low|left)$", "left end of the current range", {"int"}),
    (r"^(hi|high|right)$", "right end of the current range", {"int"}),
    (r"max|largest|biggest|best", "the best one found so far", None),
    (r"min|smallest", "the smallest one found so far", None),
    (r"^(fact|factorial|prod|product)$", "running product", NUMBER),
    (r"result|answer|ans|^res$|output", "the answer being built", None),
    (r"temp|tmp", "temporary holder", None),
    (r"flag|found|done|changed|swapped", "yes/no marker", {"bool"}),
]


def name_hint(name: str, card: Card | None = None, kind: str | None = None) -> str | None:
    """Plain meaning of a variable name; ``kind`` is the type of the value it holds."""
    lowered = name.lower()
    for pattern, meaning in (card.hints if card else {}).items():
        if re.search(pattern, lowered):
            return meaning
    for pattern, meaning, kinds in NAME_HINTS:
        if re.search(pattern, lowered) and (kinds is None or kind is None or kind in kinds):
            return meaning
    return None


def _calls(tree: ast.AST) -> set[str]:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name == "pop":
                first = node.args[0] if node.args else None
                name = "pop0" if isinstance(first, ast.Constant) and first.value == 0 else \
                    ("pop" if not node.args else "popi")
            found.add(name)
    return found


def _names(tree: ast.AST) -> set[str]:
    return {n.id.lower() for n in ast.walk(tree) if isinstance(n, ast.Name)} | \
        {a.arg.lower() for n in ast.walk(tree) if isinstance(n, ast.arguments) for a in n.args}


def _heuristic_added_to_cost(tree: ast.AST) -> bool:
    """`g + heuristic[n]` or `cost + h(n)`: a real cost and an estimate are added."""
    def mentions_h(node: ast.AST) -> bool:
        return any(isinstance(n, ast.Name) and re.search(r"heur|^h$", n.id.lower()) for n in ast.walk(node))

    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            if mentions_h(node.left) != mentions_h(node.right):
                return True
    return False


def detect(index: SourceIndex) -> Card | None:
    """The algorithm card that matches this program, if any."""
    tree, src = index.tree, index.source
    calls, names = _calls(tree), _names(tree)
    low = src.lower()
    has_visited = any(re.search(r"visit|seen|explored", n) for n in names)
    has_heuristic = any(re.search(r"heur|^h$", n) for n in names)
    functions = index.functions()
    recursive = {name for name, fn in functions.items()
                 if any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == name
                        for n in ast.walk(fn))}

    if {"heappush", "heappop"} & calls:
        if has_heuristic:
            return CARDS["astar"] if _heuristic_added_to_cost(tree) else CARDS["greedy"]
        return CARDS["ucs"]
    if any(re.search(r"best", n) for n in names) and any(re.search(r"neighbo", n) for n in names) \
            and has_heuristic and ("hill" in low or "current" in names or "state" in names):
        return CARDS["hill"]
    if "facts" in names and "rules" in names:
        return CARDS["forward"]
    if ({"popleft", "pop0"} & calls) and (has_visited or "queue" in low):
        return CARDS["bfs"]
    if "pop" in calls and has_visited and any(isinstance(n, ast.While) for n in ast.walk(tree)):
        return CARDS["dfs"]
    for name in recursive:
        fn = functions[name]
        if has_visited and any(isinstance(n, ast.For) for n in ast.walk(fn)):
            return CARDS["dfs"]
    if re.search(r"mid\w*\s*=\s*\(?.*\)?\s*//\s*2", src):
        return CARDS["binary"]
    nested = any(isinstance(n, (ast.For, ast.While)) and any(
        isinstance(m, (ast.For, ast.While)) for m in ast.walk(n) if m is not n) for n in ast.walk(tree))
    if nested and re.search(r"(\w+)\[(\w+)\]\s*,\s*\1\[\2\s*\+\s*1\]\s*=\s*\1\[\2\s*\+\s*1\]\s*,\s*\1\[\2\]", src):
        return CARDS["bubble"]
    swaps = re.search(r"\]\s*,\s*\w+\[", src)
    # the position of the smallest item so far is remembered: `if a[j] < a[m]: m = j`
    tracks_position = re.search(r"if\s+(\w+)\[(\w+)\]\s*[<>]\s*\1\[(\w+)\]\s*:\s*\3\s*=\s*\2\b", src)
    if nested and swaps and (tracks_position or re.search(r"min_?(idx|index|pos)|smallest", low)):
        return CARDS["selection"]
    if re.search(r"while\s+\w+\s*>=\s*0\s+and\s+\w+\[\w+\]\s*>\s*\w+", src):
        return CARDS["insertion"]
    for name in recursive:
        for ret in (n for n in ast.walk(functions[name]) if isinstance(n, ast.Return) and n.value is not None):
            inner = [c for c in ast.walk(ret.value) if isinstance(c, ast.Call)
                     and isinstance(c.func, ast.Name) and c.func.id == name]
            if len(inner) >= 2 and isinstance(ret.value, ast.BinOp) and isinstance(ret.value.op, ast.Add):
                return CARDS["fib_rec"]
            if inner and isinstance(ret.value, ast.BinOp) and isinstance(ret.value.op, ast.Mult):
                return CARDS["factorial_rec"]
    if re.search(r"(\w+)\s*,\s*(\w+)\s*=\s*\2\s*,\s*\1\s*%\s*\2", src):
        return CARDS["gcd"]
    if re.search(r"(\w+)\s*,\s*(\w+)\s*=\s*\2\s*,\s*\1\s*\+\s*\2", src):
        return CARDS["fib_loop"]
    if re.search(r"%\s*\w+\s*==\s*0", src) and re.search(r"range\(\s*2", src):
        return CARDS["prime"]
    for node in ast.walk(tree):
        if not isinstance(node, (ast.For, ast.While)):
            continue
        for sub in ast.walk(node):
            target = op = None
            if isinstance(sub, ast.AugAssign) and isinstance(sub.target, ast.Name):
                target, op = sub.target.id, sub.op
            elif (isinstance(sub, ast.Assign) and isinstance(sub.targets[0], ast.Name)
                  and isinstance(sub.value, ast.BinOp)
                  and any(isinstance(x, ast.Name) and x.id == sub.targets[0].id for x in ast.walk(sub.value))):
                target, op = sub.targets[0].id, sub.value.op
            if target and isinstance(op, ast.Mult) and re.search(r"fact|prod", target.lower() + low):
                return CARDS["factorial_loop"]
        if not nested:
            for sub in ast.walk(node):
                if (isinstance(sub, ast.If) and isinstance(sub.test, ast.Compare)
                        and isinstance(sub.test.ops[0], ast.Eq)
                        and any(isinstance(x, (ast.Break, ast.Return)) for x in ast.walk(sub))):
                    return CARDS["linear"]
    return None
