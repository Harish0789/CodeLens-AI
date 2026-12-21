# CodeLens AI

[![Checks](https://github.com/Harish0789/CodeLens-AI/actions/workflows/checks.yml/badge.svg)](https://github.com/Harish0789/CodeLens-AI/actions/workflows/checks.yml)
[![License MIT](https://img.shields.io/badge/license-MIT-236449)](LICENSE)

Step through a program, watch its variables change and turn a run into a printable study sheet.
I built CodeLens while revising for exams. I wanted to see exactly where my hand-written trace
and the program's actual values started to differ.

![CodeLens stepping through a loop. On the second pass x changes from 10 to 11.](docs/screenshots/loop.png)

**Try the example above.** Paste this into the Python editor, predict the output, then press **Run**.

```python
x = 10
for i in range(3):
    x = x + i
print(x)
```

In **Visualizer**, step through the three additions. The first adds zero, the second adds one
and the last adds two. The output is `13`. Open **Study Sheet** for the trace table or **Learn**
to test a prediction. [Try the same exercise in all five languages](docs/lesson.md).

## Run locally

**Only run code you trust.** Programs and proposed fixes execute on your computer. They can read
files, write files and use the network. Keep the server on loopback. [Read the safety notes](SECURITY.md).

Install Python 3.11 or later and Node.js 22.12 or later with npm. Use Python 3.13 and Node 24
to match the development environment. Download and extract the [source ZIP](https://github.com/Harish0789/CodeLens-AI/archive/refs/heads/main.zip)
or clone the repository. No AI account or API key is required.

**Windows** — Run `start.bat` from the extracted project. It sets up Python dependencies,
builds the interface and opens [CodeLens](http://127.0.0.1:8000). Stop with Ctrl+C.
After changing frontend files, rebuild with `npm --prefix frontend run build`.
Use `dev.bat` after the first setup for live reload.

**macOS and Linux** — From the project root, run

```sh
python3 -m venv backend/.venv
. backend/.venv/bin/activate
python -m pip install -r backend/requirements.txt
npm --prefix frontend ci
npm --prefix frontend run build
python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). First setup needs internet access.

## Language support

The home page checks the tools available on your computer. Run the [diagnostic](CONTRIBUTING.md#verify-your-setup)
for a real compilation and tracing check.

| Language | Tools for stepping through a run | Current limits |
| --- | --- | --- |
| Python | Project Python environment | Most complete analysis, including syntax trees, flowcharts and rule-based repairs |
| JavaScript | Node.js | Classic scripts support tracing. ES modules run without steps |
| C | GCC and GDB with Python support | With only GCC you can compile and run |
| C++ | G++ and GDB with Python support | Debugger support for library types varies |
| Java | Full JDK with compiler and JDI | Traces the main thread. A JRE alone is insufficient |

The Windows launchers look for a JDK on PATH, then in JAVA_HOME and Android Studio's bundled runtime.
Restart CodeLens after installing tools. Static analysis is most detailed for Python. Other languages
offer execution, tracing and study sheets when the relevant tools are available.

## How it works

- **Editor** accepts multiple files and prepared console input. Interactive answers rerun the program
  from the beginning, so file writes and other side effects can repeat.
- **Visualizer** replays captured steps, including variable changes, stack frames and data structures.
  Long runs may stop at a time or step limit.
- **AI Agent** uses rules by default. On the home page, choose **Watch the agent fix a bug**, then
  **Run agent**. A passing example only checks that input. Review any generated code.
- **Optional models** can use a local OpenAI-compatible endpoint or Claude. Copy
  [the example settings](backend/.env.example) to `backend/.env` and select the provider.
  Check the endpoint before sharing any code. Provider usage may incur charges.

Read the [architecture notes](docs/ARCHITECTURE.md) for the original course design.
The [dataset instructions](datasets/README.md) explain how to generate traces locally.

## Contribute

Found a wrong step? [Report a small example](https://github.com/Harish0789/CodeLens-AI/issues/new/choose)
with the expected value and the one you saw. Please remove personal data. See
[Contributing](CONTRIBUTING.md) for tests and [release notes](CHANGELOG.md) for changes.

Created and maintained by [Harish Bangaru](https://github.com/Harish0789) with AI-assisted development.
Original project code is available under the [MIT license](LICENSE). Dependencies retain their own licenses.
