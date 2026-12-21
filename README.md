# CodeLens AI — Agentic Edition

**AI-assisted program understanding through dynamic execution visualization and an agent that reasons from real execution.**

CodeLens AI runs a learner's program, records every step, shows the execution visually, and puts an
**AI agent** on top that plans, calls tools, tests its own fixes in a sandbox and explains what it found
using the values it actually observed.

Harish Bangaru

---

## Start it

Double-click **`start.bat`** (or run it from a terminal). It opens `http://127.0.0.1:8000`.
After the project files change, close that window and start it again — the page shows a red notice
when it is still talking to an engine from before the change.

The first run creates the Python environment and builds the interface if they are missing; after that it
starts in a couple of seconds. Requirements: Python 3.11+ and Node.js 20+.

Python works out of the box. The other languages use what is installed on the computer, and the language
menu says for each one whether it can be traced here:

| Language | Needs on the PATH |
| --- | --- |
| JavaScript | `node` (already required) |
| C, C++ | `gcc` / `g++` and a `gdb` built with Python (MSYS2's `mingw-w64-ucrt-x86_64-toolchain` has all three) |
| Java | a JDK (`javac`, `java`) |

For development with live reload of both parts, use **`dev.bat`** (interface on `http://localhost:5173`).

## What you can do

| Page | What it does |
| --- | --- |
| **Editor** | Write code in **Python, C, C++, Java or JavaScript**, or open files from your computer. Every file has its own tab with the name you give it; a project can have several (a second module, a header, a data file). Problems in Python are underlined as you type. When the program asks for input, its prompt appears in the console and you type the answer there, as in a terminal. |
| **Visualizer** | Step forwards and backwards through the real run, in all five languages. The step controls stay pinned at the top while you scroll. Each step shows the line worked out with its real values (`priority = 2 + heuristic['B'] = 2 + 6 = 8`). Data structures are drawn from their shape — arrays, grids, dictionaries, graphs, heaps, linked lists, trees — with the names of pointers (`cur`, `prev`) written on the nodes they point to. Call stack, flowchart (Python), output so far. |
| **Study Sheet** | One printable page for a program in any of the five languages: the input it was given (graphs are drawn), what each variable is for, the code, a trace table with the working shown for every pass, the output, how the algorithm works and what to remember. **Print / Save as PDF** saves it under the file's own name (`bubble_sort.pdf`). |
| **AI Agent** | Pick a goal — *Auto*, *Explain*, *Debug & Fix*, *Optimize*, *Ask*, *What-if* — and watch the agent work: its plan, each tool call and observation, the rules it fires, the fix or faster version it verifies, and its explanation. |
| **Code Analysis** | Time and space complexity with reasons, **Make it faster** (what costs time, the cost now and after the change), quality rating, issues found before running, structure metrics, token list, syntax tree, flowchart. |
| **Learn** | A tracing quiz generated from your own program's execution, plus the evaluation metrics the project reports. |

The menu on the left folds down to icons with the button beside the page title (or Ctrl+B).

Try it: **Home → “Watch the agent fix a bug”**, then **Run agent**.
Or: **Editor → Examples → A\* search → Study Sheet**.

Screenshots of every page, taken from the running application, are in [docs/screenshots](docs/screenshots).

## Made for studying

**The console asks, you answer.** A program that says `n = int(input("Enter number of nodes: "))` shows
`Enter number of nodes:` in the console and waits. Type the answer and press Enter; the next question
appears. You can type ahead, or paste several lines at once (one line per question). *Keep these answers*
copies what you typed into the *Prepared input* box so later runs, the visualizer, the agent and the
study sheet all reuse it. Programs that use `random` repeat exactly while you are answering.

**The study sheet** is built from the real run, not written from memory, so every number on it is one the
program actually produced. The trace table has one row per pass of the main loop (you can switch to
another loop, to one row per function call, or to one row per executed line), and the working inside a
row is spelled out: `new_cost = 0 + 2 = 2`, `'B' not in cost_so_far → True`, `heapq.heappush(pq, (8, 2, 'B'))`.
Sixteen common algorithms are recognised from the structure of the code — A\*, uniform-cost, greedy
best-first, BFS, DFS, hill climbing, forward chaining, bubble/selection/insertion sort, binary and linear
search, factorial and Fibonacci (loop and recursive forms), GCD, prime test — and get a plain-words explanation and the notes an exam
expects. Any other program gets a line-by-line account of what it did. **Print / Save as PDF** gives a
landscape handout.

**Your files, your names.** The tab strip above the editor is the project. Double-click a tab (or the
pencil) to name the file; the extension decides the language (`sort.py`, `sort.c`, `Sort.java`). **+** adds
a file, the folder button opens files from the computer — several at once if you like. The tab you are on
is the program that *Run* runs; the other files travel with it, so `from helper import area`,
`#include "util.h"`, a second Java class or `open("marks.txt")` simply work. Each program tab keeps its
own input and its own last run, so looking into a second file does not throw a trace away. The project is
remembered in this browser between visits.

**Imports work as they do in a terminal.** A Python program runs with the Python installed on the
computer, so anything installed there can be imported — `numpy`, `pandas`, `requests`, your own modules —
and files can be read and written. A chart drawn with matplotlib appears under the console instead of
opening a window. A module that is not installed gives the usual `ModuleNotFoundError`, with the `pip
install` hint.

**Five languages, one way of looking.** C and C++ are stepped by `gdb`, Java through the JDK's debugger
interface, JavaScript through Node's inspector; all three produce the same kind of steps as the Python
tracer, so the console, the Visualizer and the Study Sheet behave the same. A C `struct` reached through
pointers is drawn as the linked list or tree it is, a `malloc`'ed array is shown with its real length, a
`std::vector` or a Java `ArrayList` is a list, and a variable that was declared but never given a value is
shown as `?` instead of leftover memory. Programs that read until the input ends (`while (scanf(...) == 1)`)
have a **No more input** button in the console (Ctrl+D).

The five programs from the AI lab (A\*, uniform-cost search, BFS, hill climbing, forward chaining) are in
the Examples menu under *AI algorithms*.

**Data structures are recognised from their shape, not from their names.** A linked list is "objects of
one class, each pointing at one more of the same class"; a binary tree is the same with two pointers; a
tree has a list of children; a graph is a dictionary whose values name its own keys — or objects that
point at each other in a loop. So your own classes are drawn like the examples: a `Wagon` with a `.behind`
is a linked list, a `BST` object is drawn through its `.root`, a `Graph` object through the dictionary it
keeps. The Study Sheet shows these under *Data structures at the end of the run*, draws a small tree in
each table row as it grows, and gives lists, trees and graphs their own explanation and notes.

**Stacks and queues are recognised by what they do.** A class that keeps its items in one list is
watched while the program runs: if items always leave from the end they were put on, it is a stack; if
they leave from the other end, a queue. No names are needed — a class called `TicketLine` with `join` and
`serve` is drawn as a queue with a front and a back.

**A sheet that reads like your program.** A program without a loop is tabulated by its own lines, one row
each, with the diagram growing in the last column; what a method did is listed under the line that
called it. When there is no input, the first box of the sheet shows the picture of what the program
builds instead of an empty "input" box. (A loop still gives one row per pass, and recursion one row per
call; "Every executed line" remains available in the *Table rows* menu.)

**The agent learns structures it does not know.** Shape and behaviour name lists, trees, graphs, grids,
stacks and queues, but not every class: a `MinHeap`, a hash table, a ring buffer. When the Study Sheet
meets one, it says so and offers to ask the language model that is set up (Ollama's `llama3` by default, or Claude, or any
server that speaks the same protocol — change it in `backend/.env`). The answer is not taken on trust:

1. the model is given the class and *measurements from the run* (how many items were added and removed,
   and at which end), and replies with a name, an explanation and how to draw it;
2. the agent compares each claim it can test with what the program actually did — "last in, first out"
   is *confirmed* if every removal came from the end items were added to, *contradicted* otherwise;
3. sentences the run does not support are dropped, and known costs are corrected (`pop(0)` on a list is
   O(n), whatever the model says);
4. if nothing is contradicted you can press **Remember this**. The card is saved in
   `backend/data/learned_structures.json`.

From then on the **rule-based agent recognises that structure on its own** — also in another class that
has the same methods under a different name — draws it as a stack or queue, and explains it, with no
model running. *Learn → What the agent knows* lists the built-in and the learned cards; **Forget** removes
one. No model is trained: the model stays as it is, and what grows is the agent's own knowledge file.

**Making a program faster.** *Code Analysis → Make it faster* lists what costs time, with the cost now
and after: a list used for `in` tests, `pop(0)` on a list, recursion that repeats itself, a divisor loop
that goes past √n, a list or string rebuilt on every pass, work redone inside a loop, a queue that is
sorted each time, every pair compared in nested loops. With the **Optimize** goal (or by asking
"how can I improve the time complexity?") the agent applies the changes it can make safely, runs the old
and the new program on your input, and keeps a change only if the output is identical. It reports the
measured work — for recursive Fibonacci, 6,386 executed lines become 66 — and says plainly when the gain
cannot be seen on a small input, or when nothing can be improved.

## The agentic part, in one paragraph

The agent is a loop, not a single prompt: **perceive** (static analysis + a traced execution) → **reason**
(what do these facts mean, what should be tried) → **act** (call a tool) → **observe** → repeat, until its
goal test passes — for a bug, that means *a corrected program that the sandbox has actually run to
completion*. If a patch only moves the failure somewhere else, the agent goes round again with the patched
program. Details, diagrams and the mapping to the course concepts are in
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

### Three interchangeable brains

All three use the same seven tools and the same verification step; only the reasoning differs.

| Brain | How it reasons | Needs |
| --- | --- | --- |
| **Rule-based** (default) | Forward chaining over facts perceived from the trace; patch operators; generate-and-test search for logic errors | Nothing — works offline |
| **Local LLM** | ReAct loop (thought → action → observation) with a model on your own machine | [Ollama](https://ollama.com) running, with a model such as `llama3` |
| **Claude** | Native tool use on the Anthropic API | An API key |

Choose the brain on the AI Agent page. To enable the LLM brains, copy `backend/.env.example` to
`backend/.env` and fill it in:

```
ANTHROPIC_API_KEY=...            # enables the Claude brain
CODELENS_LOCAL_MODEL=llama3      # model served by Ollama
```

If an LLM brain cannot be reached, or cannot get a fix past the sandbox, the rule-based agent takes over
and the timeline says so.

## Project layout

```
backend/
  app/
    analyzer/     Source Code Analyzer: tokens, AST, issues, complexity, efficiency advice, flowchart
    execution/    Execution Engine: the Python tracer, the C/C++ tracer (gdb), the Java tracer (JDI) and
                  the JavaScript tracer (V8 inspector), notes for all of them (generic.py),
                  worked calculations, error knowledge, plain runners
    agents/       The agent: tools, knowledge base, repair, tutor, and the three brains;
                  the study sheet (sheet.py, sheet_generic.py), the algorithm cards (concepts.py)
                  and structure recognition (structures.py)
    evaluation/   Learning / Evaluation: tracing quiz, metrics store
    data/         Sample programs (examples, AI-lab algorithms, bug benchmark)
    main.py       HTTP API
  scripts/        evaluate_agent.py (benchmark), build_dataset.py (trace dataset)
  tests/          203 tests (the C, C++, Java and JavaScript ones are skipped where a toolchain is missing)
frontend/         React interface (Vite, Monaco editor, Mermaid)
datasets/         execution_traces.jsonl — generated execution-trace dataset
docs/             ARCHITECTURE.md, evaluation_results.md
```

## Commands

Run these from the `backend` folder.

```
.venv\Scripts\python -m pytest                      # tests
.venv\Scripts\python -m scripts.evaluate_agent      # benchmark the agent on the 50-bug set
.venv\Scripts\python -m scripts.evaluate_agent --brain local    # same, with the local LLM
.venv\Scripts\python -m scripts.build_dataset       # regenerate datasets/execution_traces.jsonl
```

After changing anything under `frontend/src`, rebuild the interface that `start.bat` serves:
`cd frontend` then `npm run build`.

## Results so far

On the built-in set of 50 faulty programs the rule-based brain produces a fix that the sandbox verifies
for **47 (94%)**. Each of those fixes also prints exactly what a separately written reference solution
prints, wherever a reference exists (46 of the 50 programs). The three it does not fix need knowledge of
the programmer's intent (a missing argument, a variable that hides a built-in, the wrong variable in a
formula). Full table: [docs/evaluation_results.md](docs/evaluation_results.md).

Read that number for what it is: the bug set was written together with the rules, so it shows the agent
covers the bug classes it was designed for. It is not a measure of how it does on arbitrary bugs — see
“Limitations” in the architecture document.

## Limits worth knowing

- Running, tracing, the console, the Visualizer and the Study Sheet cover all five languages. **Static
  analysis, the flowchart, the tracing quiz, learning new structures and the rule-based agent's diagnosis and
  repair are for Python**: they read Python's syntax tree. For C, C++, Java and JavaScript the agent runs the
  program and reports what happened; explaining or fixing those needs an LLM brain.
- Only the file in the open tab is stepped through. The project's other files run like library code: what
  they compute is used, but their lines do not appear as steps.
- In C and C++, library code is stepped over, so a comparison function handed to `qsort` or `std::sort` is
  not shown. A loop written entirely on one line is one step (and an endless one ends in a time-out, not a
  step limit). A pointer into the middle of an array shows the single value it points at.
- JavaScript is traced as a classic Node script (`require`). A file that uses `import` / `export` is run
  without steps. Function and class declarations, `else` and closing braces are not steps, because the
  JavaScript engine does not stop there. `eval` code and `#private` fields are not shown.
- For the other languages the Study Sheet recognises a smaller set of algorithms (the sorts, binary and
  linear search, factorial, Fibonacci, GCD, plus the structures a program builds) and names roles of
  variables from how they behaved in the run, which can be less precise than the Python sheet.
- A run is cut off after 1500 trace steps or about 8 seconds, so very long programs show only their beginning.
- The console works by running the program again from the start each time you answer (the program cannot
  be paused inside the sandbox). That is invisible for ordinary programs, but a program whose behaviour
  depends on the clock may not repeat exactly.
- Does the agent learn from training data? No model is trained here. The rule-based brain reasons with
  rules and searches, and what it says comes from running your program. It *does* learn in one precise
  sense: it adds cards for new data structures to its own knowledge file (see above). The local-LLM and
  Claude brains are models trained by others; this project prompts them. The file in `datasets/` is
  produced *by* the tracer and is not used to train anything.
- Learning a structure needs a language model once, for the first encounter. Only what can be observed is
  checked — where the items are kept, the order they leave in, heap or sorted order. The rest of a learned
  card is the model's wording: it is shown as such, and it can be wrong. A learned card carries over to
  another class when most method names agree, which can also be wrong for look-alike classes; forget the
  card if it misfires.
- A structure is drawn from the objects that exist when the program runs, so a class that is defined but
  never filled has nothing to draw. Very large structures are cut off (about 160 objects per variable).
- A faster version is checked on the input you gave. Identical output there is evidence, not a proof for
  every input; the agent only rewrites where the code shows that order and duplicates do not matter.
- On a study sheet, the "how it works" text comes from the built-in cards and the cards the agent has
  learned. A program that matches neither still gets its trace table and a line-by-line account.
- **A program you run here can do what it could do from a terminal**: import anything, read and write
  files, use the network. That is what "imports work normally" means, and it is right for your own code on
  your own computer. Each run still gets its own temporary folder, a time limit and a step limit, and an
  environment without anything that looks like a key or a password — but this is not a wall against
  hostile code. To get the original classroom sandbox back (a short list of safe modules, no files), start
  the app with `CODELENS_SANDBOX=strict`; it applies to Python.
- Compiled C/C++ programs are cached in the system's temp folder (`codelens_build`, newest 24 kept), so
  answering an input question does not recompile.
- The Claude brain is covered by tests with a simulated API but has not been run against the live API on
  this machine, because no key was configured. The local-LLM and rule-based brains have been run for real.
