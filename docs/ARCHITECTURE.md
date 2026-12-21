# CodeLens AI — architecture and the agentic design

This document explains how the system is built, with the emphasis on **what makes it agentic** and where
each idea from the AI course appears in the code.

## 1. From an "AI module" to an agent

The Review-1 design was a pipeline: analyse → execute → visualise → hand the trace to an AI module that
writes an explanation. The AI there is *reactive*: one input, one output, no decisions.

An agent is different in four ways, and the system now has all four:

| Property | What it means here | Where |
| --- | --- | --- |
| **Goal-directed** | It is given a goal ("make this program work", "explain why x is 13"), not a prompt to complete | `agents/runner.py`, goal test in `workspace.judge` |
| **Chooses its own actions** | It decides which tool to call next from what it has observed so far | `agents/offline.py`, `claude_brain.py`, `local_brain.py` |
| **Acts on an environment and observes the result** | Tools run real analysis and real executions; the result comes back as an observation | `agents/workspace.py` |
| **Iterates until the goal test passes** | A fix is re-executed; if it fails or exposes another bug, the agent goes round again | `OfflineAgent.debug`, the LLM tool loops |

The practical consequence: the agent cannot present a fix it has not run, and what it says about runtime
behaviour is read from a trace rather than predicted from the source text. That is the gap the literature
survey identified in AI coding assistants ("reason mainly from static code; may hallucinate runtime
behaviour").

## 2. The agent in course terms (PEAS)

| | |
| --- | --- |
| **Performance measure** | The corrected program runs to completion in the sandbox (and prints the expected output when one is given); the explanation cites observed steps and values; few tool calls |
| **Environment** | The learner's program, its input, the sandbox that executes it. Fully observable through tools, deterministic, sequential, static while the agent thinks |
| **Actuators** | Tool calls: analyse, execute + trace, inspect steps, follow a variable, test a candidate fix, compare two runs |
| **Sensors** | The observations returned by those tools: syntax errors, issues, error type and line, variable values per step, loop counts, output |

Agent type: a **goal-based, knowledge-based agent** with an internal model of the environment (the
execution trace kept in its workspace). With an LLM brain the same loop is driven by a learned model
instead of hand-written rules.

## 3. The loop

```
              ┌──────────────────────────────────────────────────────────────┐
              │                         WORKSPACE                            │
              │   code · input · analysis · trace · candidate fix · memory   │
              └──────────────────────────────────────────────────────────────┘
                     ▲ observations                         │ actions
                     │                                      ▼
   ┌─────────┐   ┌──────────┐   ┌───────────┐   ┌──────────┐   ┌──────────┐   ┌───────┐
   │ Planner │──▶│ Analyzer │──▶│  Tracer   │──▶│ Diagnoser│──▶│ Repairer │──▶│Verifier│
   └─────────┘   └──────────┘   └───────────┘   └──────────┘   └──────────┘   └───┬───┘
        ▲         static          execute +       facts →        candidate        │
        │         analysis        trace           rules →        patches          │ goal test
        │                                         strategies                      │
        │            failed, or the failure moved: go round again                 │
        └─────────────────────────────────────────────────────────────────────────┤
                                                                                  │ passed
                                                                              ┌───▼───┐
                                                                              │ Tutor │  explanation
                                                                              └───────┘  grounded in the trace
```

The roles are parts of one agent sharing a blackboard (the workspace). Each role's output is streamed to
the interface as it happens, so the reasoning is visible: plan, thoughts, tool calls with their arguments
and observations, rules fired, the search, the verdict.

### Tools (the agent's actuators and sensors) — `agents/workspace.py`

| Tool | What it does |
| --- | --- |
| `analyze_code` | Static analysis: syntax check, 26 kinds of likely bug, structure, complexity |
| `run_program` | Executes in the sandbox with line-level tracing; returns output, error, final variables, loop counts, last steps |
| `inspect_steps` | The line, what happened and the variable values for a range of executed steps |
| `variable_history` | Every value one variable took, with step and line |
| `test_fix` | Runs a complete candidate program and applies the goal test. The only way a fix becomes "verified" |
| `test_speedup` | Runs a rewritten program beside the original and counts the work of both. Passes only if the output is identical and the work did not grow. The only way a faster version becomes "verified" |
| `compare_runs` | What-if: runs a modified program or input and reports what differs from the original run |

All three brains use exactly these tools, so they are interchangeable and comparable.

## 4. The rule-based brain

### 4.1 Diagnoser: a knowledge-based agent with forward chaining — `agents/knowledge.py`

1. **Perception** turns the analysis and the trace into facts. For

   ```python
   for i in range(5):
       print(10 / i)
   ```

   the working memory receives

   ```
   (error, ZeroDivisionError)   (error_line, 2)   (divisor, i)
   (divisor_is_loop_var, i, 1)  (range_from_zero, 1)
   ```

   Facts come from the run, not from guesses: `divisor_is_loop_var` is established by locating the divisor
   in the syntax tree of the failing line and checking the trace value that was 0 at the failing step.

2. **Inference**: 33 IF–THEN rules are matched against working memory and fired until nothing new can be
   derived (`forward_chain`). Rule patterns contain variables (`?v`, `?L`) that are bound by unification.

   ```
   ZD1  IF (error ZeroDivisionError) ∧ (divisor_is_loop_var ?v ?L) ∧ (range_from_zero ?L)
        THEN (strategy range_start_one 90 ?L)
   ZD3  IF (error ZeroDivisionError) ∧ (divisor ?d)
        THEN (strategy guard_divisor 60 ?d)
   ```

   Both fire here. Each rule carries a justification sentence, which is what the learner reads as the root
   cause, and a priority.

3. **Decision**: derived `strategy` facts are ordered by priority — the specific explanation (the loop
   counter starts at 0) outranks the generic one (guard the division).

### 4.2 Repairer — `agents/repair.py`

- **Patch operators** (30): each strategy is a small, targeted source edit made at the position given by
  the syntax tree — change `range(5)` to `range(1, 5)`, wrap a statement in a guard, convert an `input()`
  with `int()`, add a base case, insert `i += 1` at the end of a loop body, and so on. Edits are textual
  and minimal so the learner sees a small diff in their own code and style.
- **Syntax repair**: when the program does not parse there is no trace, so the candidates come from the
  parser's message (missing colon, unclosed bracket, `=` for `==`, `else if`, indentation …) and are
  checked with the parser.
- **Search for logic errors**: when nothing crashes but the output is wrong, there is no error to reason
  from. The Repairer performs a **generate-and-test search**:
  - *state*: a program one edit away from the learner's;
  - *operators*: swap a comparison or arithmetic operator, shift a `range` bound, change a small constant,
    swap `and`/`or` — only on lines that actually executed;
  - *goal test*: the program's output equals the expected output;
  - *strategy*: breadth-first over single edits, ordered so that boundaries and comparisons (the most
    common slips) are tried first; at most 140 candidates, tested in parallel.

### 4.3 Verifier

Every candidate is executed. Three outcomes drive the loop:

- **pass** → the goal is reached;
- **fails the same way** → rejected, next candidate;
- **fails differently** (the first failure is gone and another appears) → kept in reserve; if nothing
  passes, the agent adopts it and starts a new round with the patched program.

That last case is what makes multi-bug programs work. For

```python
nums = [1, 2, 3]
for i in range(len(nums) + 1)
    print('n=' + nums[i])
```

the agent needs three rounds: add the colon (now it parses) → trim the range (the IndexError is gone, a
TypeError appears) → convert to `str` (passes). The interface shows all three, and the answer lists the
problems in the order they were met.

### 4.4 Tutor — `agents/tutor.py`

Explanations are assembled from the syntax tree (what a line *is*) and the trace (what it *did*): "line 3
repeats the block once for each value of `i`; in this run: 5 iterations (`i` = 1, 2, 3, 4, 5)". Questions
are routed by intent — a variable, a line, loops, output, calls, efficiency — to the matching evidence.

## 5. The LLM brains

| | Claude — `claude_brain.py` | Local LLM — `local_brain.py` |
| --- | --- | --- |
| Protocol | Native tool use on the Messages API | ReAct: one JSON object per turn, an action or the final answer |
| Model | `claude-opus-5-5` by default | Whatever Ollama serves (`llama3` by default); any OpenAI-compatible endpoint works |
| Reasoning shown | Summarised thinking and commentary between tool calls | The `thought` field of each step |

The system prompt tells the model the one rule that matters: observe before you claim, and a fix that has
not passed `test_fix` is not finished. Two safeguards do not rely on the model following it:

- a corrected program that appears only in the model's answer is executed by the Verifier before it is
  shown, and labelled *not verified* if it fails;
- if the model cannot reach a verified fix, the rule-based agent takes over, and the timeline says so.

In a live run with `llama3` (8B, on this laptop) the model inspected the failing steps, followed the loop
variable, proposed a fix, was told by the sandbox that its fix had a syntax error, revised it twice and
passed on the third attempt — the same act–observe–revise loop, driven by a model instead of rules.

## 6. The seven modules of the Review-1 design

| Module | Implementation |
| --- | --- |
| 1. Code Editor | `frontend/src/components/CodeEditor.jsx`, `common.jsx` (file tabs) — Monaco, a project of named files, language menu, examples, live problem markers |
| 2. Source Code Analyzer | `backend/app/analyzer/` — `static.py` (tokens, AST), `issues.py`, `complexity.py`, `flow.py` |
| 3. Execution Engine | `backend/app/execution/` — `sandbox.py`, `tracer_runtime.py` (Python, in its own process), `c_trace.py` + `c_gdb.py` (C / C++), `java_trace.py` + `JavaTracer.java`, `js_trace.py` + `js_tracer.mjs`, `trace.py` (steps), `generic.py` (notes for the C-family languages), `calc.py` (worked calculations) |
| 4. Visualization Engine | `frontend/src/pages/VisualizerPage.jsx`, `components/DataView.jsx`, `GraphDrawing.jsx`, `FlowChart.jsx`, `Console.jsx` |
| 5. AI Explanation Engine | `backend/app/agents/` — now an agent with three brains |
| 6. Error Analysis | Before: `analyzer/issues.py`. During: tracer limits and exception capture. After: `execution/errors.py`, `agents/knowledge.py` |
| 7. Learning / Evaluation | `backend/app/evaluation/` — `quiz.py`, `store.py`; `frontend/src/pages/LearnPage.jsx`. Study sheet: `agents/sheet.py`, `agents/concepts.py`, `frontend/src/pages/SheetPage.jsx` |

### How a program is traced

The learner's code runs in a separate Python process under `sys.settrace`. For every line, call, return
and exception in user code the tracer stores the call stack and a serialised snapshot of the variables.
`trace.py` then turns raw events into *steps* that answer "which line just ran and what does the state
look like afterwards", computes which variables changed, infers branch decisions and loop iteration
numbers, and writes a one-sentence note per step. Limits (1500 events, 8 seconds, call depth 150) turn an
infinite loop into a truncated trace the agent can reason about instead of a hang.

**What the program is allowed to do.** The child process is the computer's own Python (the interpreter
this app's environment was created from), started in a temporary folder that also holds the other files
of the learner's project. It can import whatever is installed there and read and write files — a program
behaves as it would from a terminal. That was a deliberate change: the first versions had an import
allow-list and no `open()`, which is safer but makes `import numpy` or reading a data file fail in a tool
whose purpose is to show what a program really does. What remains: a separate process, a time limit, a
step limit, and an environment stripped of anything that looks like a credential. Setting
`CODELENS_SANDBOX=strict` restores the allow-list and withholds `open` / `eval` / `exec`. Only the file
in the editor is traced (it is compiled under its own pseudo file name); imported project files and
libraries run at full speed. Figures a program draws with matplotlib are returned as images.

### Tracing C, C++, Java and JavaScript — one event format, four debuggers

The Python tracer's raw output — a list of `line` / `call` / `return` / `exception` events, each with the
call stack and its variables — is the interface of the Execution Engine. Every other language is traced
by a small adapter that produces exactly that, so `trace.build_trace`, the Visualizer, the console and
the study sheet are shared. `trace.trace_any(language, …)` picks the adapter; a language whose tools are
missing falls back to a plain compile-and-run (`runners.py`).

| Language | How the program is stepped | Where |
| --- | --- | --- |
| C, C++ | compiled with `-g -O0`; **gdb** single-steps it, driven by a script in gdb's own Python | `c_trace.py`, `c_gdb.py` |
| Java | the JDK's debugger interface (**JDI**) from a small Java program | `java_trace.py`, `JavaTracer.java` |
| JavaScript | **V8's inspector** inside Node, from a worker thread | `js_trace.py`, `js_tracer.mjs` |

Some decisions in the C / C++ adapter are worth stating, because they decide what a learner sees:

- *Only the learner's lines are steps.* gdb is told to step over every library folder it lands in, and a
  constructor or destructor the compiler generated is not shown.
- *Structures.* A `struct` or object is serialised with its members, and pointers are followed, so a
  linked list arrives as linked objects and is recognised by the same shape rules as a Python one. NULL
  is the "no object" value. `std::vector`, `map`, `string`, `stack` … are read through the pretty-printers
  that ship with the compiler and arrive as lists, dictionaries and strings.
- *Uninitialised memory is shown as `?`.* The program is compiled with `-ftrivial-auto-var-init=pattern`
  and `malloc` is wrapped at link time to fill new blocks with the same byte, so a variable that was
  declared and never assigned has a recognisable filler instead of leftovers. A local appears once its
  declaration has run.
- *Heap arrays have a length.* The wrapped `malloc` / `calloc` / `realloc` / `new` keep a table of live
  blocks; a pointer to the start of a block is drawn as an array of the block's real size.
- *Input.* Standard input is a file. A probe linked into the program reports how far it has been read, so
  each typed line can be written into the output where the program consumed it; when a read hits the end
  in interactive mode the run stops with `needs_input`, as the Python tracer does.
- *Crashes are steps.* A signal (SIGSEGV, SIGFPE …) or an uncaught C++ exception becomes an `exception`
  event on the learner's line, with an entry in the error knowledge base (`errors.py`).

**Notes without a syntax tree** (`execution/generic.py`). For Python the per-step notes come from the
AST. For the C family a light scanner (`CIndex`) finds each `if` / `for` / `while` / `do-while`, its
condition and where its body starts — enough to decide from the trace whether a branch was taken and
which pass of a loop a step belongs to. Simple statements are rewritten as Python (`total += node->data`
→ `total += node.data`) so that the same worked-calculation code can substitute the recorded values; the
result is written back in the language's own words (`&&`, `true`, `NULL`). The study sheet for these
languages (`agents/sheet_generic.py`) has the same parts as the Python sheet and is built from the trace
plus that scanner; algorithm cards are matched by the shape of the text.

### A project of several files

The interface keeps a list of named files; the extension of a name decides the language. The tab of a
program file is also the switch for which program is studied: every request carries that file's text as
`code`, its name as `filename`, and the other files as `files`. The engine writes them next to the
program before running it (names are reduced to a plain file name first, so nothing can be written
outside the run folder), compiles the ones that are sources of the same language, and leaves the rest to
be opened as data. Each program tab keeps its own prepared input and its last trace.

### Recognising data structures by shape — `agents/structures.py`, `frontend/src/components/structures.js`

Nothing is drawn from a class name. The tracer records every object with its attributes, following
references up to 40 objects deep (plain nested containers stop at 4). A value is then classified by what
it points at:

| Shape of a value | Recognised as |
| --- | --- |
| object with one reference to an object of its own class | linked list (a second, backward reference makes it doubly linked; a reference back to the start makes it circular) |
| object with two such references | binary tree; its in-order sequence being sorted makes it a binary search tree |
| object holding a list or dictionary of objects of its own class | tree (a dictionary of children is a trie) |
| the same, but some object is reached twice or through a loop | graph of objects |
| dictionary whose values are collections that name its own keys | graph (with costs when the values are pairs or dictionaries) |
| list of equally long lists | grid |

Attribute names decide only what the shape cannot: whether a `None` field is an empty child, and which of
two children is the left one. A wrapper object (`LinkedList` with `head`, `BST` with `root`, `Graph` with
its dictionary) is looked through one attribute deep. The interface draws each structure once per step and
writes the names of variables that point into it on the nodes they point to; the study sheet and the
explanation describe the same structures in words (size, height, traversal order, directed or not).

This is rule-based and deliberately so: a rule either matches the recorded objects or it does not, so the
drawing cannot show a structure that is not there. An unfamiliar structure still gets the general
drawing (objects as nodes, references as arrows).

### Structures known by behaviour, and a learning agent for the rest — `agents/learning.py`

The shape rules say *what a structure looks like*; a class that wraps a list looks like any other. Two
such structures are defined by behaviour, and behaviour can be observed. The states the list settles in
between method calls are recorded, and every change is located at the front or the end:

- items only ever added and removed at one end → **stack** (last in, first out);
- added at one end, removed from the other → **queue** (first in, first out);
- anything else — nothing removed in this run, or the class rearranges its items (a heap, a sorted
  list) — is *not* claimed. A `MinHeap` with a method called `push` is therefore not taken for a stack.

For what remains unknown the agent has the four parts of a learning agent (Russell & Norvig, ch. 2):

| Part | Here |
| --- | --- |
| Performance element | the recogniser: shape rules, behaviour (stack / queue), then the learned cards |
| Teacher | a language model, asked once per unknown class — whichever is configured (local Ollama model, Claude, any OpenAI-compatible server) |
| Critic | the execution trace: each testable claim is compared with what the program did |
| Learning element | `save()`: a proposal that survived the critic becomes a card in `data/learned_structures.json` |

What the critic can decide from a trace:

- the attribute named as holding the items exists and held a list (or a dictionary) throughout;
- **LIFO / FIFO** — every state the list went through is recorded; additions and removals are located
  at the front or the end. "Stack" is confirmed when removals happen at the end items are added to,
  "queue" when they happen at the other end, and contradicted in the opposite case;
- **heap order / sorted order** — checked in every recorded state with three or more items;
- costs the rule base already knows (`pop(0)`, `insert(0, x)` on a list are O(n)) overrule the model.

A contradicted proposal cannot be saved. A confirmed behaviour also chooses the drawing (stack, queue,
heap), whatever the model suggested, and sentences asserting an order the run did not show are removed.
Everything else in the card — the wording of the explanation — is the model's and is labelled as such.

A card stores a signature of the class it was learned from (method names, attribute kinds). It matches
the same class again, and another class when at least 60% of the method names agree and exactly one
attribute has the same role, so `Pile` with `things` is recognised from a card learned on `Stack` with
`items`. Recognition after learning involves no model: with Ollama switched off, the learned structures
are still named, drawn and explained.

### Efficiency advice and the Optimize goal — `analyzer/optimize.py`, `agents/offline.py`

`optimize.suggest` walks the syntax tree for constructs whose cost is hidden: membership tests on a list,
`pop(0)`, overlapping recursion, a divisor loop past √n, a list or string rebuilt on each pass, a scan
repeated on unchanged data, a queue re-sorted every pass, all-pairs loops. Each finding carries the cost
now and the cost after. Some also carry a *rewrite* — but only when the code shows the change is safe
(for a list turned into a set: it is never printed, indexed, counted or looped over).

The Optimize goal is the agent loop again, with a different goal test:

```
perceive   analyze_code, run_program
propose    one rewrite at a time
act        test_speedup(code)      <- run original and candidate on the same input, count the work
observe    PASS only if the output is identical and the work did not grow
keep / discard, then look for the next rewrite in the program as it now is
explain    what changed, the measurements, what is left to the learner
```

Work is measured by a second, light tracer mode that only counts executed lines and calls, so the whole
run is compared even when a step-by-step trace would be cut off at 1500 steps. A program that is broken
is repaired first; a question such as "how can I improve the time complexity?" starts this goal, while
"what is the time complexity?" is answered from the analysis.

### How `input()` is answered from the console

The learner's program runs to completion inside the sandbox process, so it cannot be paused half-way to
wait for a person. The console therefore uses **re-execution** (the technique Python Tutor uses): when
the program calls `input()` and no line is left, the tracer stops and returns the status `needs_input`
with the prompt and the line number. The interface shows the prompt with a text field; the answer is
appended to the input and the program is run again from the start. To make every re-run identical up to
the new question, `random` is seeded with a number chosen once per session. The same seed and the same
answers are then passed to the visualizer, the agent's tools, the quiz and the study sheet, so all of
them describe one and the same run. The positions of the typed text inside the output (`input_spans`)
are recorded so the console can colour what the learner typed.

### Worked calculations — `execution/calc.py`

For every step the executed statement is rewritten with the values it used. An `ast.NodeTransformer`
substitutes names first and look-ups second, giving a chain a learner can follow:
`priority = new_cost + heuristic[neighbor]` → `priority = 2 + heuristic['B'] = 2 + 6 = 8`. Conditions
become `8 > 3 → True`; values that cannot be shown briefly (a whole dictionary) keep their name.

### How a study sheet is built — `agents/sheet.py`

1. **Trace** the program with the learner's input.
2. **Choose the rows.** Every loop is located in the trace; the *main loop* is the one that accounts for
   the most executed steps. Each pass of it becomes a row. Programs without a loop get one row per
   function call (recursion) or per executed line; the reader can also choose.
3. **Choose the columns**: the variables that change inside that loop, scalars first, containers after.
   A cell holds the value at the end of the pass and is highlighted if the pass changed it.
4. **Write the working** for each row from the worked calculations of the steps in that pass. Steps of an
   inner loop are grouped under the line that started them, so one row reads like the hand-worked
   examples in a textbook.
5. **Describe the variables** by role — counter, current item, accumulator, best-so-far, flag, queue,
   stack, priority queue, walker, parameter … — derived from how the code uses each name (a variable
   filled by `heappop` and pushed with `heappush` is a priority queue), in the spirit of Sajaniemi's
   *roles of variables*.
6. **Recognise the algorithm** (`agents/concepts.py`): structural tests on the syntax tree, e.g. "a heap
   whose priority adds a heuristic look-up to an accumulated cost" is A\*, the same without the heuristic
   is uniform-cost search. A recognised algorithm brings a card with its idea, steps, notes and
   complexity, and algorithm-specific meanings for variable names. This is a small knowledge base, not a
   language model; an unrecognised program falls back to a line-by-line account from the Tutor.

## 7. Evaluation

**Agent benchmark** (`scripts/evaluate_agent.py`, results in `evaluation_results.md`): 50 faulty programs
in 13 bug categories. The agent sees the code and the input, and the expected output only for logic errors.
A result counts as *correct* when the fix is verified by re-execution **and** prints what a separately
written reference solution prints (46 of the 50 have a reference; the other four are crashes with no
single right behaviour, where running to completion is the criterion).

| Brain | Programs | Verified | Correct | Avg. time |
| --- | --- | --- | --- | --- |
| Rule-based | 50 | 47 (94%) | 47 (94%) | 0.18 s |

Not fixed: a call with a missing argument, a variable named `sum` hiding the built-in, and a formula using
the wrong variable. All three need knowledge of what the programmer meant.

**Learner-facing metrics** (Learn page, stored in SQLite): tracing accuracy and time per question from the
quiz, debugging success from agent runs on faulty programs, usefulness from star ratings, most frequent
error types.

**Execution-trace dataset** (`datasets/execution_traces.jsonl`): 112 traced programs, 6,619 steps, in the
schema from the report.

## 8. Limitations — read before quoting the numbers

- **The benchmark is not independent.** The 50 programs were written alongside the rules, so 94% shows
  that the agent covers the bug classes it was designed for. It says nothing about arbitrary bugs. The next
  step is an outside benchmark such as QuixBugs (40 single-line defects, already cited in the report),
  where a rule-based repairer should be expected to score far lower and an LLM brain higher.
- **"Verified" means the program ran to completion**, plus matched the expected output when one was given.
  For crash-type bugs with no expected output, a fix can run and still not be what the learner intended.
- **The search handles one edit.** A logic error that needs two simultaneous changes is not found.
- **Python only for the rules.** Tracing, the console, the Visualizer and the study sheet now cover C,
  C++, Java and JavaScript as well, but static analysis, the flowchart, the quiz, the learning element and
  the rule-based diagnosis and repair read Python's syntax tree. For the other languages the agent runs
  the program and reports; reasoning about them needs an LLM brain.
- **The other tracers were tested on classroom-sized programs** on one Windows machine (gcc 13 / gdb 14,
  JDK 22, Node 22). In C and C++ library code is stepped over (a `qsort` comparator is not shown), a loop
  written on one line is a single step, and the worked calculations cover simple statements only. The
  generic study sheet knows fewer algorithms than the Python one and infers the role of a variable from
  its behaviour in the run.
- **A learned card is only partly verified.** The critic checks where the items live and the order in
  which they leave; the explanatory text comes from the model unverified, and a small local model does
  get details wrong (during testing llama3 called a stack "always sorted" — the filter removed it, but
  it will not catch every such sentence). Matching a card to a differently named class is a heuristic.
  The learner approves each card, and can forget it.
- **A faster version is verified on one input.** Equal output on the learner's input does not prove the
  programs are equivalent; that is why rewrites are only attempted under strict conditions, and why the
  report says so. Counting executed lines also cannot see a saving that happens inside one built-in
  operation, which the report states instead of claiming a speed-up it did not measure.
- **Algorithm recognition is pattern matching** over eighteen algorithm cards (sixteen algorithms, two of
  them in loop and recursive form), each written in its usual form. An
  unusual implementation may not be recognised (it still gets a correct trace table), and a program that
  merely looks like one of them could be labelled as it.
- **The study sheet has been checked by reading it**, against a hand-worked A\* example and the bundled
  programs. Whether it helps learners more than a plain trace has not been measured.
- **The Claude brain has not been run against the live API here** (no key was configured). Its loop is
  covered by tests with a simulated client.
- **No user study yet.** The comparison with conventional debugging information (objective 9) needs
  learners; the Learn module collects the measurements for it.
- **There is no security sandbox any more by default.** A program can import any installed module, use
  files and the network, exactly as from a terminal. That is appropriate for a learner's own code on their
  own machine and would be wrong for a public server; `CODELENS_SANDBOX=strict` restores the restricted
  mode for Python, and nothing equivalent exists for the compiled languages.

## 9. What changed from the first prototype

The earlier project folder contained the interface shell only (an editor with placeholder panels; no
backend). This edition adds the execution engine and tracer, the static analyzer, the visualizer, the
agent with three brains, multi-language running, the quiz and metrics, the dataset builder, the benchmark
and the test suite.

**Sixth round:** programs run like in a terminal (any import, files, charts); a project of several named
files; step-by-step tracing, console input and study sheets for C, C++, Java and JavaScript; the sheet is
saved as a PDF under the file's own name.

**Fifth round:** stacks and queues recognised by behaviour; study sheets of loop-free programs follow
the learner's own lines with the diagram first; the interface reports an engine that was not restarted.

**Fourth round:** the learning element — unknown structures are learned from a replaceable language
model, checked against the trace, and remembered as cards the rule-based agent uses on its own.

**Third round:** data structures recognised by shape and drawn for any class, the Optimize goal with
its verified rewrites and the efficiency advice, a pinned player and foldable menu, opening files.

**Second round** (after first use): a console that asks for input the way the program does, worked
calculations on every step, and the study sheet with its algorithm cards and weighted-graph drawing.
