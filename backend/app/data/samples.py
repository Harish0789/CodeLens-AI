"""Sample programs: the editor's example menu, the execution-trace dataset and
the agent benchmark all draw from this one list.

``EXAMPLES`` are correct programs that are worth visualising.
``BUGS`` are faulty programs.  Each has a ``bug_type`` and, where the intended
behaviour is unambiguous, a reference ``fixed`` version; the benchmark derives
the expected output from that reference, never from the agent's own answer.
``give_expected`` marks logic errors, where a learner has to say what the
right output is because nothing crashes.
"""
from __future__ import annotations

EXAMPLES: list[dict] = [
    {"id": "running_total", "title": "Running total (the motivating example)", "stdin": "",
     "code": "x = 10\nfor i in range(3):\n    x = x + i\n\nprint(x)\n"},
    {"id": "factorial_loop", "title": "Factorial with a loop", "stdin": "5",
     "code": 'n = int(input("Enter a number: "))\nfact = 1\nfor i in range(1, n + 1):\n'
             '    fact = fact * i\nprint("Factorial:", fact)\n'},
    {"id": "factorial_recursive", "title": "Factorial with recursion", "stdin": "",
     "code": "def fact(n):\n    if n <= 1:\n        return 1\n    return n * fact(n - 1)\n\n"
             "print(fact(5))\n"},
    {"id": "fibonacci", "title": "Fibonacci sequence", "stdin": "",
     "code": "a, b = 0, 1\nseries = []\nfor _ in range(8):\n    series.append(a)\n"
             "    a, b = b, a + b\nprint(series)\n"},
    {"id": "fib_recursive", "title": "Fibonacci with recursion (call tree)", "stdin": "",
     "code": "def fib(n):\n    if n <= 1:\n        return n\n    return fib(n - 1) + fib(n - 2)\n\n"
             "print(fib(5))\n"},
    {"id": "bubble_sort", "title": "Bubble sort", "stdin": "",
     "code": "nums = [5, 2, 9, 1, 6]\nn = len(nums)\nfor i in range(n):\n"
             "    for j in range(n - 1 - i):\n        if nums[j] > nums[j + 1]:\n"
             "            nums[j], nums[j + 1] = nums[j + 1], nums[j]\nprint(nums)\n"},
    {"id": "binary_search", "title": "Binary search", "stdin": "",
     "code": "def search(items, target):\n    lo, hi = 0, len(items) - 1\n    while lo <= hi:\n"
             "        mid = (lo + hi) // 2\n        if items[mid] == target:\n            return mid\n"
             "        elif items[mid] < target:\n            lo = mid + 1\n        else:\n"
             "            hi = mid - 1\n    return -1\n\n"
             "print(search([2, 5, 8, 12, 16, 23, 38], 23))\n"},
    {"id": "largest", "title": "Find the largest number", "stdin": "",
     "code": "numbers = [12, 45, 7, 23, 56, 31]\nlargest = numbers[0]\nfor value in numbers:\n"
             "    if value > largest:\n        largest = value\nprint(\"Largest:\", largest)\n"},
    {"id": "word_count", "title": "Count words with a dictionary", "stdin": "",
     "code": 'text = "the cat and the hat and the bat"\ncounts = {}\nfor word in text.split():\n'
             "    counts[word] = counts.get(word, 0) + 1\nprint(counts)\n"},
    {"id": "gcd", "title": "Greatest common divisor (Euclid)", "stdin": "48\n18",
     "code": "a = int(input())\nb = int(input())\nwhile b != 0:\n    a, b = b, a % b\nprint(a)\n"},
    {"id": "prime_check", "title": "Prime check", "stdin": "29",
     "code": "n = int(input())\nis_prime = n > 1\nfor d in range(2, int(n ** 0.5) + 1):\n"
             "    if n % d == 0:\n        is_prime = False\n        break\n"
             'print(n, "is prime" if is_prime else "is not prime")\n'},
    {"id": "palindrome", "title": "Palindrome check", "stdin": "level",
     "code": 'word = input()\nif word == word[::-1]:\n    print(word, "is a palindrome")\n'
             'else:\n    print(word, "is not a palindrome")\n'},
    {"id": "matrix", "title": "2-D list (matrix) totals", "stdin": "",
     "code": "grid = [[1, 2, 3], [4, 5, 6], [7, 8, 9]]\nrow_totals = []\nfor row in grid:\n"
             "    total = 0\n    for value in row:\n        total += value\n"
             "    row_totals.append(total)\nprint(row_totals)\n"},
    {"id": "stack_class", "title": "Stack (class with a list)", "stdin": "",
     "code": "class Stack:\n    def __init__(self):\n        self.items = []\n\n"
             "    def push(self, value):\n        self.items.append(value)\n\n"
             "    def pop(self):\n        return self.items.pop()\n\n"
             "stack = Stack()\nfor n in [1, 2, 3]:\n    stack.push(n)\nprint(stack.pop(), stack.pop())\n"},
    {"id": "linked_list", "title": "Linked list", "stdin": "",
     "code": "class Node:\n    def __init__(self, value):\n        self.value = value\n"
             "        self.next = None\n\nhead = Node(1)\nhead.next = Node(2)\n"
             "head.next.next = Node(3)\n\ntotal = 0\nnode = head\nwhile node is not None:\n"
             "    total += node.value\n    node = node.next\nprint(total)\n"},
    {"id": "graph_bfs", "title": "Graph traversal (BFS)", "stdin": "",
     "code": 'graph = {"A": ["B", "C"], "B": ["D"], "C": ["D"], "D": []}\nvisited = []\n'
             'queue = ["A"]\nwhile queue:\n    node = queue.pop(0)\n    if node not in visited:\n'
             "        visited.append(node)\n        queue.extend(graph[node])\nprint(visited)\n"},
]

# Search and reasoning algorithms from the AI lab. Each asks for its input with input(); the
# prepared answers below describe the 7-node graph used in the A* worked example.
AI_LAB: list[dict] = [
    {"id": 'astar', "title": 'A* search', "stdin": '7\nA B C D E F G\n7\n6\n4\n4\n2\n1\n0\n8\nA B 2\nA C 5\nB D 4\nB E 1\nC F 2\nD G 7\nE G 3\nF G 1\nA\nG',
     "code": 'import heapq\n\ndef a_star(graph, heuristic, start, goal):\n    pq = [(heuristic[start], 0, start)]   \n    parent = {start: None}\n    cost_so_far = {start: 0}\n\n    while pq:\n        f, g, node = heapq.heappop(pq)\n\n        if node == goal:\n            path = []\n            while node is not None:\n                path.append(node)\n                node = parent[node]\n            path.reverse()\n\n            print("\\nGoal reached!")\n            print("Path:", " -> ".join(path))\n            print("Minimum Cost:", g)\n            return\n\n        for neighbor, weight in graph[node]:\n            new_cost = g + weight\n\n            if neighbor not in cost_so_far or new_cost < cost_so_far[neighbor]:\n                cost_so_far[neighbor] = new_cost\n                parent[neighbor] = node\n                priority = new_cost + heuristic[neighbor]\n                heapq.heappush(pq, (priority, new_cost, neighbor))\n\n    print("Goal not reachable!")\n\nn = int(input("Enter number of nodes: "))\nnodes = input("Enter node labels: ").split()\n\ngraph = {node: [] for node in nodes}\n\nprint("Enter heuristic values:")\nheuristic = {}\nfor node in nodes:\n    heuristic[node] = int(input(f"{node}: "))\n\ne = int(input("Enter number of edges: "))\nprint("Enter edges (u v cost):")\n\nfor _ in range(e):\n    u, v, w = input().split()\n    graph[u].append((v, int(w)))\n\nstart = input("Enter start node: ")\ngoal = input("Enter target node: ")\n\na_star(graph, heuristic, start, goal)\n'},
    {"id": 'ucs', "title": 'Uniform-cost search', "stdin": '7\nA B C D E F G\n8\nA B 2\nA C 5\nB D 4\nB E 1\nC F 2\nD G 7\nE G 3\nF G 1\nA\nG',
     "code": 'import heapq\n\ndef uniform_cost_search(graph, start, goal):\n    pq = [(0, start)]\n    visited = set()\n\n    while pq:\n        cost, node = heapq.heappop(pq)\n        if node in visited:\n            continue\n\n        visited.add(node)\n\n        if node == goal:\n            print("\\nGoal reached!")\n            print("Minimum Cost:", cost)\n            return\n\n        for neigh, w in graph[node]:\n            if neigh not in visited:\n                heapq.heappush(pq, (cost + w, neigh))\n    print("Goal not reachable!")\n\nn = int(input("Enter the no of nodes: "))\nlabels = input("Enter the node labels: ").split()\n\ngraph = {node: [] for node in labels}\nm = int(input("Enter the no of edges: "))\nprint("Enter the edges (u v cost):")\nfor _ in range(m):\n    u, v, w = input().split()\n    graph[u].append((v, int(w)))\n\nstart = input("Enter the start node: ")\ngoal = input("Enter the goal node: ")\n\nuniform_cost_search(graph, start, goal)\n'},
    {"id": 'bfs', "title": 'Breadth-first search', "stdin": '5\nA B C D E\n5\nA B\nA C\nB D\nC D\nD E\nA',
     "code": 'from collections import deque\n\n\ndef bfs_traversal(graph, start):\n    visited = set()\n    queue = deque()\n    order = []\n    visited.add(start)\n    queue.append(start)\n    while queue:\n        node = queue.popleft()\n        order.append(node)\n        for neigh in graph[node]:\n            if neigh not in visited:\n                visited.add(neigh)\n                queue.append(neigh)\n    return order\n\nn = int(input("Enter the no of nodes:"))\nnodes = input("Enter the node labels:").split()\n\ngraph = {node: [] for node in nodes}\nm = int(input("Enter the no of edges:")) \nprint("Enter the edges (u, v): ")\nfor _ in  range(m):\n    u, v = input().split()\n    graph[u].append(v)\n\nstart  = input("Enter the start node: ")\norder = bfs_traversal(graph, start)\n\nprint("BFS Traversal: ", order)\n'},
    {"id": 'hill_climbing', "title": 'Hill climbing', "stdin": '3\nC A B\nA B C',
     "code": 'def heuristic(state, goal):\n    count = 0\n\n    for i in range(len(state)):\n        if state[i] == goal[i]:\n            count += 1\n\n    return count\n\n\nn = int(input("Enter number of blocks: "))\n\ninitial = input("Enter initial arrangement: ").split()\ngoal = input("Enter goal arrangement: ").split()\n\ncurrent = initial\n\nprint("\\nInitial State:", current)\nprint("Heuristic:", heuristic(current, goal))\n\nwhile current != goal:\n\n    current_h = heuristic(current, goal)\n    best_state = current\n    best_h = current_h\n\n    for i in range(n):\n        for j in range(i + 1, n):\n\n            neighbor = current.copy()\n            neighbor[i], neighbor[j] = neighbor[j], neighbor[i]\n\n            h = heuristic(neighbor, goal)\n\n            if h > best_h:\n                best_h = h\n                best_state = neighbor\n\n    if best_h <= current_h:\n        print("\\nNo better state found.")\n        print("Hill climbing stopped.")\n        break\n\n    current = best_state\n\n    print("\\nNext State:", current)\n    print("Heuristic:", best_h)\n\nif current == goal:\n    print("\\nGoal state reached!")\nelse:\n    print("\\nGoal state could not be reached.")\n'},
    {"id": 'forward_chaining', "title": 'Forward chaining', "stdin": '2\nA B\n3\nA B -> C\nC -> D\nD A -> E\nE',
     "code": '# Forward Chaining\n\nn = int(input("Enter number of facts: "))\nfacts = set(input("Enter facts separated by space: ").split())\n\nr = int(input("Enter number of rules: "))\nrules = []\n\nfor i in range(r):\n    rule = input(f"Enter rule {i + 1} (premises -> conclusion): ")\n    left, right = rule.split("->")\n    \n    premises = left.strip().split()\n    conclusion = right.strip()\n    \n    rules.append((premises, conclusion))\n\ngoal = input("Enter goal: ").strip()\n\nchanged = True\n\nwhile changed:\n    changed = False\n\n    for premises, conclusion in rules:\n        if all(p in facts for p in premises) and conclusion not in facts:\n            facts.add(conclusion)\n            changed = True\n            print("Derived:", conclusion)\n\nif goal in facts:\n    print("Goal", goal, "can be derived.")\nelse:\n    print("Goal", goal, "cannot be derived.")\n'},
]

BUGS: list[dict] = [
    # ------------------------------------------------------------ arithmetic
    {"id": "zero_division", "title": "Division by zero", "bug_type": "ZeroDivisionError",
     "code": "a = 10\nb = 0\nprint(a / b)\n", "fixed": None,
     "hint": "Look at the value of the divisor right before the division."},
    {"id": "zero_division_stored", "title": "Division result stored, then used", "bug_type": "ZeroDivisionError",
     "code": "total = 50\ncount = 0\naverage = total / count\nprint(average)\n", "fixed": None,
     "hint": "What should happen when there is nothing to average?"},
    {"id": "loop_counter_divisor", "title": "Loop counter used as a divisor", "bug_type": "ZeroDivisionError",
     "code": "for i in range(4):\n    print(12 // i)\n",
     "fixed": "for i in range(1, 4):\n    print(12 // i)\n",
     "hint": "Which value does range() produce first?"},
    {"id": "average_of_empty", "title": "Average of an empty list", "bug_type": "ZeroDivisionError",
     "code": "marks = []\ntotal = sum(marks)\nprint(total / len(marks))\n", "fixed": None,
     "hint": "How long is the list?"},
    # --------------------------------------------------------------- indexing
    {"id": "off_by_one_range", "title": "Loop runs one index too far", "bug_type": "IndexError",
     "code": "nums = [3, 5, 7]\nfor i in range(len(nums) + 1):\n    print(nums[i])\n",
     "fixed": "nums = [3, 5, 7]\nfor i in range(len(nums)):\n    print(nums[i])\n",
     "hint": "What is the last valid index of a list with 3 items?"},
    {"id": "while_less_equal", "title": "while with <= len", "bug_type": "IndexError",
     "code": "nums = [4, 8, 15]\ntotal = 0\ni = 0\nwhile i <= len(nums):\n    total += nums[i]\n"
             "    i += 1\nprint(total)\n",
     "fixed": "nums = [4, 8, 15]\ntotal = 0\ni = 0\nwhile i < len(nums):\n    total += nums[i]\n"
              "    i += 1\nprint(total)\n",
     "hint": "For which value of i does the condition still let the loop run?"},
    {"id": "look_ahead", "title": "Comparing with the next element", "bug_type": "IndexError",
     "code": "temps = [18, 21, 19, 24]\nrises = 0\nfor i in range(len(temps)):\n"
             "    if temps[i + 1] > temps[i]:\n        rises += 1\nprint(rises)\n",
     "fixed": "temps = [18, 21, 19, 24]\nrises = 0\nfor i in range(len(temps) - 1):\n"
              "    if temps[i + 1] > temps[i]:\n        rises += 1\nprint(rises)\n",
     "hint": "What is i + 1 on the last iteration?"},
    {"id": "one_based_range", "title": "1-based loop over a list", "bug_type": "IndexError",
     "code": "names = ['Asha', 'Ravi', 'Meena']\nfor i in range(1, len(names) + 1):\n"
             "    print(names[i])\n",
     "fixed": "names = ['Asha', 'Ravi', 'Meena']\nfor i in range(len(names)):\n    print(names[i])\n",
     "hint": "Python indexes start at 0."},
    # ------------------------------------------------------------------ names
    {"id": "misspelt_name", "title": "Misspelt variable name", "bug_type": "NameError",
     "code": "total = 0\nfor n in [1, 2, 3]:\n    total += n\nprint(totl)\n",
     "fixed": "total = 0\nfor n in [1, 2, 3]:\n    total += n\nprint(total)\n",
     "hint": "Compare the spelling with the name used above."},
    {"id": "no_start_value", "title": "Accumulator without a starting value", "bug_type": "NameError",
     "code": "prices = [120, 80, 45]\nfor p in prices:\n    total += p\nprint(total)\n",
     "fixed": "prices = [120, 80, 45]\ntotal = 0\nfor p in prices:\n    total += p\nprint(total)\n",
     "hint": "What is total before the first += runs?"},
    {"id": "misspelt_function", "title": "Misspelt function name", "bug_type": "NameError",
     "code": "def square(x):\n    return x * x\n\nprint(sqaure(6))\n",
     "fixed": "def square(x):\n    return x * x\n\nprint(square(6))\n",
     "hint": "Check the name in the call against the definition."},
    {"id": "global_in_function", "title": "Changing a global inside a function", "bug_type": "UnboundLocalError",
     "code": "count = 0\n\ndef visit():\n    count += 1\n\nvisit()\nvisit()\nprint(count)\n",
     "fixed": "count = 0\n\ndef visit():\n    global count\n    count += 1\n\nvisit()\nvisit()\nprint(count)\n",
     "hint": "Assigning inside a function creates a local variable."},
    # ------------------------------------------------------------------ types
    {"id": "text_plus_number", "title": "Joining text and a number", "bug_type": "TypeError",
     "code": "age = 20\nprint('Age: ' + age)\n",
     "fixed": "age = 20\nprint('Age: ' + str(age))\n",
     "hint": "What are the types on both sides of the +?"},
    {"id": "input_arithmetic", "title": "Arithmetic on input()", "bug_type": "TypeError", "stdin": "7",
     "code": "n = input('Number: ')\nprint(n + 5)\n",
     "fixed": "n = int(input('Number: '))\nprint(n + 5)\n",
     "hint": "What type does input() return?"},
    {"id": "input_comparison", "title": "Comparing input() with a number", "bug_type": "TypeError",
     "stdin": "21",
     "code": "age = input('Age: ')\nif age >= 18:\n    print('adult')\nelse:\n    print('minor')\n",
     "fixed": "age = int(input('Age: '))\nif age >= 18:\n    print('adult')\nelse:\n    print('minor')\n",
     "hint": "Text cannot be compared with a number."},
    {"id": "range_of_text", "title": "range() of input()", "bug_type": "TypeError", "stdin": "3",
     "code": "times = input()\nfor i in range(times):\n    print('hello', i)\n",
     "fixed": "times = int(input())\nfor i in range(times):\n    print('hello', i)\n",
     "hint": "range() needs a whole number."},
    {"id": "loop_over_number", "title": "Looping over a number", "bug_type": "TypeError",
     "code": "n = 3\nfor i in n:\n    print(i)\n",
     "fixed": "n = 3\nfor i in range(n):\n    print(i)\n",
     "hint": "A for-loop needs a sequence."},
    {"id": "missing_return", "title": "Function without return", "bug_type": "TypeError",
     "code": "def add(a, b):\n    total = a + b\n\nprint(add(2, 3) + 1)\n",
     "fixed": "def add(a, b):\n    total = a + b\n    return total\n\nprint(add(2, 3) + 1)\n",
     "hint": "What does the call add(2, 3) evaluate to?"},
    {"id": "list_called", "title": "Round brackets instead of square", "bug_type": "TypeError",
     "code": "scores = [70, 85, 90]\nprint(scores(0))\n",
     "fixed": "scores = [70, 85, 90]\nprint(scores[0])\n",
     "hint": "How do you read an item from a list?"},
    {"id": "sort_returns_none", "title": "Storing the result of sort()", "bug_type": "TypeError",
     "code": "nums = [3, 1, 2]\nnums = nums.sort()\nprint(nums[0])\n",
     "fixed": "nums = [3, 1, 2]\nnums.sort()\nprint(nums[0])\n",
     "hint": "What does list.sort() return?"},
    {"id": "append_returns_none", "title": "Storing the result of append()", "bug_type": "TypeError",
     "code": "items = []\nitems = items.append(5)\nprint(len(items))\n",
     "fixed": "items = []\nitems.append(5)\nprint(len(items))\n",
     "hint": "What does list.append() return?"},
    {"id": "wrong_argument_count", "title": "Too few arguments", "bug_type": "TypeError",
     "code": "def area(width, height):\n    return width * height\n\nprint(area(5))\n",
     "fixed": "def area(width, height):\n    return width * height\n\nprint(area(5, 5))\n",
     "hint": "Count the parameters in the definition."},
    {"id": "shadowed_builtin", "title": "A variable hides a built-in", "bug_type": "TypeError",
     "code": "sum = 0\nfor n in [1, 2, 3]:\n    sum = sum + n\nprint(sum([4, 5]))\n",
     "fixed": "total = 0\nfor n in [1, 2, 3]:\n    total = total + n\nprint(sum([4, 5]))\n",
     "hint": "What is `sum` after the loop?"},
    # ----------------------------------------------------- lookups / methods
    {"id": "count_with_dict", "title": "Counting with += on a new key", "bug_type": "KeyError",
     "code": "votes = ['a', 'b', 'a']\ncount = {}\nfor v in votes:\n    count[v] += 1\nprint(count)\n",
     "fixed": "votes = ['a', 'b', 'a']\ncount = {}\nfor v in votes:\n"
              "    count[v] = count.get(v, 0) + 1\nprint(count)\n",
     "hint": "What does count[v] mean the first time v appears?"},
    {"id": "missing_key", "title": "Reading a key that is not there", "bug_type": "KeyError",
     "code": "stock = {'pen': 4, 'book': 2}\nitem = 'ruler'\nprint(stock[item])\n", "fixed": None,
     "hint": "Is the key in the dictionary?"},
    {"id": "push_instead_of_append", "title": "A method from another language", "bug_type": "AttributeError",
     "code": "stack = []\nstack.push(3)\nstack.push(8)\nprint(stack)\n",
     "fixed": "stack = []\nstack.append(3)\nstack.append(8)\nprint(stack)\n",
     "hint": "How do you add to the end of a Python list?"},
    {"id": "length_method", "title": ".length() on a string", "bug_type": "AttributeError",
     "code": "word = 'hello'\nprint(word.length())\n",
     "fixed": "word = 'hello'\nprint(len(word))\n",
     "hint": "Length is a function in Python, not a method."},
    {"id": "decimal_text_to_int", "title": "int() of a decimal", "bug_type": "ValueError", "stdin": "3.5",
     "code": "n = int(input())\nprint(n * 2)\n",
     "fixed": "n = float(input())\nprint(n * 2)\n",
     "hint": "Can int() read text with a decimal point?"},
    # --------------------------------------------------- recursion and loops
    {"id": "no_base_case", "title": "Recursion without a base case", "bug_type": "RecursionError",
     "code": "def fact(n):\n    return n * fact(n - 1)\n\nprint(fact(5))\n",
     "fixed": "def fact(n):\n    if n <= 1:\n        return 1\n    return n * fact(n - 1)\n\nprint(fact(5))\n",
     "hint": "When does the function stop calling itself?"},
    {"id": "same_argument", "title": "Recursion that makes no progress", "bug_type": "RecursionError",
     "code": "def total(n):\n    if n == 0:\n        return 0\n    return n + total(n)\n\nprint(total(3))\n",
     "fixed": "def total(n):\n    if n == 0:\n        return 0\n    return n + total(n - 1)\n\nprint(total(3))\n",
     "hint": "Does the argument get smaller?"},
    {"id": "wrong_direction_recursion", "title": "Recursion moving away from the base case",
     "bug_type": "RecursionError",
     "code": "def countdown(n):\n    if n == 0:\n        return\n    print(n)\n    countdown(n + 1)\n\ncountdown(3)\n",
     "fixed": "def countdown(n):\n    if n == 0:\n        return\n    print(n)\n    countdown(n - 1)\n\ncountdown(3)\n",
     "hint": "Is n getting closer to 0?"},
    {"id": "skipped_base_case", "title": "Base case that is jumped over", "bug_type": "RecursionError",
     "code": "def odd_sum(n):\n    if n == 0:\n        return 0\n    return n + odd_sum(n - 2)\n\nprint(odd_sum(5))\n",
     "fixed": "def odd_sum(n):\n    if n <= 0:\n        return 0\n    return n + odd_sum(n - 2)\n\nprint(odd_sum(5))\n",
     "hint": "Does n ever equal exactly 0?"},
    {"id": "loop_never_ends", "title": "Loop variable never changes", "bug_type": "InfiniteLoop",
     "code": "i = 0\nwhile i < 5:\n    print(i)\n",
     "fixed": "i = 0\nwhile i < 5:\n    print(i)\n    i += 1\n",
     "hint": "What changes i?"},
    {"id": "loop_wrong_direction", "title": "Loop variable moves the wrong way", "bug_type": "InfiniteLoop",
     "code": "i = 3\nwhile i > 0:\n    print(i)\n    i += 1\n",
     "fixed": "i = 3\nwhile i > 0:\n    print(i)\n    i -= 1\n",
     "hint": "Is i getting closer to 0?"},
    {"id": "grow_while_iterating", "title": "List grows while it is iterated", "bug_type": "InfiniteLoop",
     "code": "nums = [1, 2, 3]\nfor n in nums:\n    nums.append(n * 2)\nprint(nums)\n",
     "fixed": "nums = [1, 2, 3]\nfor n in nums[:]:\n    nums.append(n * 2)\nprint(nums)\n",
     "hint": "How many items does the loop still have to visit?"},
    # ----------------------------------------------------------------- syntax
    {"id": "missing_colon", "title": "Missing colon", "bug_type": "SyntaxError",
     "code": "for i in range(3)\n    print(i)\n",
     "fixed": "for i in range(3):\n    print(i)\n", "hint": "How does a block header end?"},
    {"id": "unclosed_bracket", "title": "Unclosed bracket", "bug_type": "SyntaxError",
     "code": "name = 'Ada'\nprint('Hello', name\n",
     "fixed": "name = 'Ada'\nprint('Hello', name)\n", "hint": "Count the brackets."},
    {"id": "assign_in_condition", "title": "= instead of ==", "bug_type": "SyntaxError",
     "code": "x = 5\nif x = 5:\n    print('five')\n",
     "fixed": "x = 5\nif x == 5:\n    print('five')\n", "hint": "Which operator compares?"},
    {"id": "else_if", "title": "else if instead of elif", "bug_type": "SyntaxError",
     "code": "n = -4\nif n > 0:\n    print('positive')\nelse if n < 0:\n    print('negative')\n",
     "fixed": "n = -4\nif n > 0:\n    print('positive')\nelif n < 0:\n    print('negative')\n",
     "hint": "Python has its own keyword for this."},
    {"id": "print_statement", "title": "print without parentheses", "bug_type": "SyntaxError",
     "code": "print 'hello'\n", "fixed": "print('hello')\n", "hint": "print is a function."},
    {"id": "body_not_indented", "title": "Body not indented", "bug_type": "IndentationError",
     "code": "def greet():\nprint('hi')\n\ngreet()\n",
     "fixed": "def greet():\n    print('hi')\n\ngreet()\n", "hint": "Where does the function body start?"},
    {"id": "two_problems", "title": "A syntax error hiding a runtime error", "bug_type": "SyntaxError",
     "code": "nums = [1, 2, 3]\nfor i in range(len(nums) + 1)\n    print(nums[i] * 2)\n",
     "fixed": "nums = [1, 2, 3]\nfor i in range(len(nums)):\n    print(nums[i] * 2)\n",
     "hint": "Fix what Python reports, then run again."},
    # ---------------------------------------------- logic errors (no crash)
    {"id": "logic_range_bound", "title": "Factorial stops one short", "bug_type": "LogicError",
     "give_expected": True, "expected_output": "120\n",
     "code": "n = 5\nfact = 1\nfor i in range(1, n):\n    fact = fact * i\nprint(fact)\n",
     "fixed": "n = 5\nfact = 1\nfor i in range(1, n + 1):\n    fact = fact * i\nprint(fact)\n",
     "hint": "Which values of i does the loop use?"},
    {"id": "logic_wrong_operator", "title": "Subtracting instead of adding", "bug_type": "LogicError",
     "give_expected": True, "expected_output": "15\n",
     "code": "total = 0\nfor i in range(1, 6):\n    total -= i\nprint(total)\n",
     "fixed": "total = 0\nfor i in range(1, 6):\n    total += i\nprint(total)\n",
     "hint": "Follow total step by step."},
    {"id": "logic_wrong_comparison", "title": "Largest value found with <", "bug_type": "LogicError",
     "give_expected": True, "expected_output": "9\n",
     "code": "values = [4, 9, 2, 7]\nbest = values[0]\nfor v in values:\n    if v < best:\n"
             "        best = v\nprint(best)\n",
     "fixed": "values = [4, 9, 2, 7]\nbest = values[0]\nfor v in values:\n    if v > best:\n"
              "        best = v\nprint(best)\n",
     "hint": "When should best be replaced?"},
    {"id": "logic_wrong_start", "title": "Product starts at 0", "bug_type": "LogicError",
     "give_expected": True, "expected_output": "24\n",
     "code": "product = 0\nfor n in [2, 3, 4]:\n    product = product * n\nprint(product)\n",
     "fixed": "product = 1\nfor n in [2, 3, 4]:\n    product = product * n\nprint(product)\n",
     "hint": "What is 0 times anything?"},
    {"id": "logic_integer_division", "title": "Average with //", "bug_type": "LogicError",
     "give_expected": True, "expected_output": "2.5\n",
     "code": "marks = [2, 3]\nprint(sum(marks) // len(marks))\n",
     "fixed": "marks = [2, 3]\nprint(sum(marks) / len(marks))\n",
     "hint": "What does // do with the remainder?"},
    {"id": "logic_even_test", "title": "Counting odd instead of even", "bug_type": "LogicError",
     "give_expected": True, "expected_output": "4\n",
     "code": "evens = 0\nfor n in range(1, 10):\n    if n % 2 == 1:\n        evens += 1\nprint(evens)\n",
     "fixed": "evens = 0\nfor n in range(1, 10):\n    if n % 2 == 0:\n        evens += 1\nprint(evens)\n",
     "hint": "When is a number even?"},
    {"id": "logic_wrong_variable", "title": "The wrong variable is used", "bug_type": "LogicError",
     "give_expected": True, "expected_output": "24\n",
     "code": "width = 4\nheight = 6\narea = width * width\nprint(area)\n",
     "fixed": "width = 4\nheight = 6\narea = width * height\nprint(area)\n",
     "hint": "Is every variable used?"},
    {"id": "logic_two_mistakes", "title": "Two logic mistakes at once", "bug_type": "LogicError",
     "give_expected": True, "expected_output": "15\n",
     "code": "total = 1\nfor i in range(1, 5):\n    total += i\nprint(total)\n",
     "fixed": "total = 0\nfor i in range(1, 6):\n    total += i\nprint(total)\n",
     "hint": "Check both the starting value and the range."},
]


def example_menu() -> list[dict]:
    """Everything the editor's example menu offers."""
    menu = [{"id": e["id"], "title": e["title"], "group": "Programs to explore", "code": e["code"],
             "stdin": e.get("stdin", ""), "expected_output": None} for e in EXAMPLES]
    menu += [{"id": e["id"], "title": e["title"], "group": "AI algorithms (search and reasoning)",
              "code": e["code"], "stdin": e["stdin"], "expected_output": None} for e in AI_LAB]
    menu += [{"id": b["id"], "title": f"{b['title']}  ({b['bug_type']})", "group": "Programs with a bug",
              "code": b["code"], "stdin": b.get("stdin", ""), "expected_output": b.get("expected_output"),
              "needs_expected": bool(b.get("give_expected")), "hint": b["hint"]} for b in BUGS]
    return menu
