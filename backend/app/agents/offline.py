"""Rule-based agent brain - works with no API key and no network.

A goal-based agent made of cooperating roles that share one workspace:

    Planner   -> decides the plan and when to re-plan
    Analyzer  -> static analysis tool
    Tracer    -> execution + tracing tool
    Diagnoser -> forward chaining over facts perceived from analysis + trace
    Repairer  -> patch operators / generate-and-test search
    Verifier  -> re-executes every candidate (the goal test)
    Tutor     -> grounded explanation of what was found

The loop is sense -> think -> act -> observe and repeats: a patch that only
moves the failure somewhere else sends the agent round again with the patched
program, until the goal test passes or no strategy is left.
"""
from __future__ import annotations

import ast
import re
from typing import Iterator

from ..analyzer import optimize as advisor
from ..analyzer.source import SourceIndex
from . import tutor
from .knowledge import diagnose
from .repair import Candidate, Repairer, replace_node, search_logic_fix, syntax_candidates
from .workspace import Workspace, call_tool, normalise_output

MAX_ROUNDS = 5
MAX_CANDIDATES = 8
LABEL = "Rule-based agent (offline)"

PLANS = {
    "debug": ["Analyse the code without running it", "Execute it and record the trace",
              "Diagnose the root cause (forward chaining)", "Generate candidate fixes",
              "Verify by re-executing", "Explain the result"],
    "explain": ["Analyse the code without running it", "Execute it and record the trace",
                "Study how the values evolve", "Write the grounded explanation"],
    "ask": ["Analyse the code without running it", "Execute it and record the trace",
            "Look up the evidence for the question", "Answer from the evidence"],
    "whatif": ["Run the original program", "Apply the change", "Run the changed program and compare",
               "Report the differences"],
    "optimize": ["Analyse the code without running it", "Execute it and measure the work it does",
                 "Find the constructs that cost the most", "Rewrite and test each change in the sandbox",
                 "Keep only what gives the same output", "Explain the result"],
}
MAX_SPEEDUPS = 5
WANTS_SPEED = re.compile(r"optimi[sz]|faster|speed.?up|quicker|more efficient|improve\w* .{0,30}(complex|efficien|"
                         r"performance|speed|time|run)|reduce\w* .{0,30}(complex|time|step)|better .{0,20}(complex|way|"
                         r"algorithm)|too slow|make it (fast|quick)")


def preview(args: dict) -> dict:
    return {k: (v if not isinstance(v, str) or len(v) <= 4000 else v[:4000] + "…")
            for k, v in args.items()}


class OfflineAgent:
    def __init__(self, ws: Workspace, goal: str, question: str = ""):
        self.ws = ws
        self.goal = goal
        self.question = question.strip()
        self.seq = 0
        self.step = 0
        self.result: tuple[bool, str, dict] = (False, "", {})
        self.patches: list[dict] = []
        self.rounds = 0
        self.searched = 0
        self.rules_fired: list[dict] = []
        self.problems: list[str] = []  # one line per failure met, in the order they were found
        self.first: dict = {}      # analysis / trace / diagnosis of the learner's original code

    # ------------------------------------------------------------- events
    def ev(self, kind: str, agent: str, **data) -> dict:
        return {"type": kind, "agent": agent, "step": self.step, **data}

    def thought(self, agent: str, text: str) -> dict:
        return self.ev("thought", agent, text=text)

    def use(self, agent: str, tool: str, **args) -> Iterator[dict]:
        self.seq += 1
        call_id = f"call_{self.seq}"
        yield self.ev("tool_call", agent, id=call_id, tool=tool, args=preview(args))
        self.result = call_tool(self.ws, tool, args)
        ok, summary, data = self.result
        yield self.ev("tool_result", agent, id=call_id, tool=tool, ok=ok, summary=summary, data=data)

    def final(self, answer: str, goal: str, **extra) -> dict:
        fix = self.ws.fix
        return {"type": "final", "agent": "Tutor", "goal": goal, "answer": answer,
                "fix": fix, "verified": bool(fix and fix["verified"]),
                "optimization": self.ws.speedup if goal == "optimize" else None,
                "rules": self.rules_fired, "patches": self.patches,
                "stats": {"tool_calls": self.ws.tool_calls, "executions": self.ws.executions,
                          "rounds": self.rounds, "rules_fired": len(self.rules_fired),
                          "candidates_searched": self.searched}, **extra}

    # --------------------------------------------------------------- entry
    def run(self) -> Iterator[dict]:
        ws = self.ws
        if not ws.is_python:
            yield from self.other_language()
            return
        goal = self.goal
        if goal == "ask" and self.is_whatif(self.question):
            goal = "whatif"
        if goal == "ask" and re.search(r"\b(error|wrong|crash|fail|bug|fix|broken|not work|doesn'?t work)",
                                       self.question.lower()):
            goal = "debug"
        if goal == "ask" and WANTS_SPEED.search(self.question.lower()):
            goal = "optimize"   # "how can I make this faster?" is a request to try, not only to describe
        if goal == "whatif":
            yield from self.whatif()
            return
        if goal == "auto":
            # perceive first, then choose the goal from what was observed
            yield from self.use("Analyzer", "analyze_code", code="")
            if ws.last_analysis["ok"]:
                self.step = 1
                yield from self.use("Tracer", "run_program", code="", stdin="")
            broken = not ws.last_analysis["ok"] or ws.last_trace["status"] != "ok" or (
                ws.expected_output is not None
                and normalise_output(ws.last_trace["stdout"]) != normalise_output(ws.expected_output))
            goal = "debug" if broken else "explain"
            self.step = 0
            yield self.thought("Planner", "The program " + (
                "does not behave correctly, so my goal becomes: find the cause and repair it."
                if broken else "runs correctly, so my goal becomes: explain how it works."))
            preloaded = True
        else:
            preloaded = False
        yield self.ev("plan", "Planner", goal=goal, steps=PLANS[goal])
        if goal == "debug":
            yield from self.debug(preloaded)
        elif goal == "explain":
            yield from self.explain(preloaded)
        elif goal == "optimize":
            yield from self.optimize(preloaded)
        else:
            yield from self.ask(preloaded)

    # --------------------------------------------------------------- debug
    def report_diagnosis(self, diag: dict) -> Iterator[dict]:
        for item in diag["evidence"]:
            yield self.ev("thought", "Diagnoser", text=item, evidence=True)
        for firing in diag["firings"]:
            rule = {"rule": firing.rule.name, "text": firing.text,
                    "derived": [f"{d[0]}({', '.join(str(x) for x in d[1:])})" for d in firing.derived]}
            self.rules_fired.append(rule)
            yield self.ev("inference", "Diagnoser", **rule)
        if not diag["strategies"]:
            yield self.thought("Diagnoser", "No rule in my knowledge base matches these facts, so "
                                            "I cannot derive a repair strategy for this failure.")

    def debug(self, preloaded: bool = False) -> Iterator[dict]:
        ws = self.ws
        code = ws.code
        seen = {code}
        for round_no in range(1, MAX_ROUNDS + 1):
            self.rounds = round_no
            current = "" if code == ws.code else code
            if round_no > 1:
                self.step = 0
                yield self.thought("Planner", f"Round {round_no}: the patch changed the situation, so I "
                                              f"analyse and run the patched program again.")
            if not (preloaded and round_no == 1):
                self.step = 0
                yield from self.use("Analyzer", "analyze_code", code=current)
            analysis = ws.last_analysis
            if not analysis["ok"]:
                self.step = 2
                diag = diagnose(code, analysis, None)
                err = analysis["syntax_error"]
                self.problems.append(f"{err['type']} on line {err['line']}: {err['message']}")
                self.first.setdefault("data", (analysis, None, diag))
                yield from self.report_diagnosis(diag)
                self.step = 3
                chosen = self.pick_syntax_fix(code, analysis["syntax_error"])
                if chosen is None:
                    yield self.thought("Repairer", "None of my syntax repair operators makes this "
                                                   "line parse, so I stop here and explain the error.")
                    break
                yield self.thought("Repairer", f"{chosen.title}. I checked the candidate with the "
                                               f"parser: it gets further than before, so I keep it.")
                self.patches.append({"title": chosen.title, "why": chosen.why})
                code = chosen.code
                seen.add(code)
                continue
            if not (preloaded and round_no == 1):
                self.step = 1
                yield from self.use("Tracer", "run_program", code=current, stdin="")
            trace = ws.last_trace
            self.step = 2
            diag = diagnose(code, analysis, trace, ws.expected_output)
            self.first.setdefault("data", (analysis, trace, diag))
            if trace["status"] == "ok" and ("output_mismatch",) not in diag["facts"]:
                if round_no > 1:
                    yield self.thought("Planner", "Goal test passed: the patched program runs to "
                                                  "completion. I stop the repair loop.")
                break
            if trace["error"]:
                where = f" on line {trace['error']['line']}" if trace["error"].get("line") else ""
                self.problems.append(f"{trace['error']['type']}{where}: {trace['error']['message']}")
            else:
                self.problems.append("Wrong output: the program runs but does not print what was expected")
            yield from self.report_diagnosis(diag)
            if not diag["strategies"]:
                break
            self.step = 3
            adopted = yield from self.repair_round(code, analysis, trace, diag, seen)
            if adopted is None:
                break
            code = adopted
            if ws.fix and ws.fix["verified"] and ws.fix["code"] == code:
                break

        self.step = 4
        if code != ws.code:
            if not (ws.fix and ws.fix["code"] == code and ws.fix["verified"]):
                summary = "; ".join(p["title"] for p in self.patches)
                yield from self.use("Verifier", "test_fix", code=code, explanation=summary)
        else:
            ws.fix = None  # never present a candidate that was not adopted
        self.step = 5
        analysis, trace, diag = self.first["data"]
        if analysis["ok"] and trace["status"] == "ok" and ("output_mismatch",) not in diag["facts"]:
            answer = tutor.healthy_report(ws.code, analysis, trace)
        else:
            answer = tutor.debug_report(source=ws.code, trace=trace, analysis=analysis, diagnosis=diag,
                                        patches=self.patches, fix=ws.fix, attempts=self.rounds,
                                        searched=self.searched, problems=self.problems)
        yield self.final(answer, "debug")

    def pick_syntax_fix(self, code: str, err: dict) -> Candidate | None:
        """First candidate that parses, or whose syntax error moved further down."""
        best = None
        for cand in syntax_candidates(code, err):
            try:
                ast.parse(cand.code)
                return cand
            except SyntaxError as exc:
                moved = (exc.lineno or 0) > (err.get("line") or 0)
                if moved and best is None:
                    best = cand
        return best

    def repair_round(self, code: str, analysis: dict, trace: dict, diag: dict, seen: set[str]):
        ws = self.ws
        repairer = Repairer(code, trace, analysis)
        old = ((trace.get("error") or {}).get("type"), (trace.get("error") or {}).get("line"))
        partial: Candidate | None = None
        tried = 0
        for strategy in diag["strategies"]:
            if strategy["name"] == "mutation_search":
                yield self.thought("Repairer", "There is no crash to point at, so I search: I make "
                                               "one small edit at a time (an operator, a boundary, a "
                                               "constant) on the lines that executed and test each "
                                               "variant against the expected output.")
                found, tested = search_logic_fix(code, repairer.index, trace, ws.stdin,
                                                 ws.expected_output, normalise_output, seed=ws.seed, files=ws.files)
                self.searched += tested
                yield self.ev("search", "Repairer", tested=tested, found=found is not None,
                              text=(f"Tested {tested} single-edit variants; one produces the expected "
                                    f"output: {found.title}." if found else
                                    f"Tested {tested} single-edit variants; none produces the expected output."))
                if found is not None:
                    self.step = 4
                    yield from self.use("Verifier", "test_fix", code=found.code,
                                        explanation=found.title)
                    if self.result[2].get("passed"):
                        self.patches.append({"title": found.title, "why": found.why})
                        return found.code
                continue
            for cand in repairer.candidates(strategy):
                if cand.code in seen or tried >= MAX_CANDIDATES:
                    continue
                seen.add(cand.code)
                tried += 1
                self.step = 3
                yield self.thought("Repairer", f"Strategy `{strategy['name']}` → {cand.title}.")
                self.step = 4
                yield from self.use("Verifier", "test_fix", code=cand.code,
                                    explanation=f"{cand.title}. {cand.why}")
                data = self.result[2]
                if data.get("passed"):
                    self.patches.append({"title": cand.title, "why": cand.why})
                    return cand.code
                err = data.get("error") or {}
                new = (err.get("type"), err.get("line"))
                moved = new != old and (new[0] != old[0] or (new[1] or 0) > (old[1] or 0))
                if moved and partial is None:
                    partial = cand
                yield self.thought("Verifier", f"That candidate {data.get('verdict', 'failed')}. "
                                   + ("It moved the failure, so I keep it in reserve."
                                      if moved else "Rejected."))
        if partial is not None:
            yield self.thought("Planner", "No single patch reaches the goal, but one of them fixed "
                                          "this failure and exposed a different one. I adopt it and "
                                          "go round the loop again.")
            self.patches.append({"title": partial.title, "why": partial.why})
            return partial.code
        return None

    # ------------------------------------------------------------- explain
    def perceive(self, preloaded: bool) -> Iterator[dict]:
        if not preloaded:
            self.step = 0
            yield from self.use("Analyzer", "analyze_code", code="")
            if self.ws.last_analysis["ok"]:
                self.step = 1
                yield from self.use("Tracer", "run_program", code="", stdin="")

    def explain(self, preloaded: bool = False) -> Iterator[dict]:
        ws = self.ws
        yield from self.perceive(preloaded)
        analysis = ws.last_analysis
        if not analysis["ok"]:
            self.step = 3
            yield self.thought("Planner", "The program does not parse, so there is no execution to "
                                          "explain. I switch to diagnosing the syntax error.")
            yield from self.debug(preloaded=True)
            return
        trace = ws.last_trace
        self.step = 2
        changed = list(dict.fromkeys(ch["name"] for s in trace["steps"] for ch in s["changes"]
                                     if ch["kind"] == "upd"))[:3]
        if changed:
            yield self.thought("Tutor", "To explain the behaviour I need the story of the variables "
                                        f"that change most: {', '.join('`' + n + '`' for n in changed)}.")
        for name in changed:
            yield from self.use("Tutor", "variable_history", name=name)
        self.step = 3
        yield self.final(tutor.explain_program(ws.code, analysis, trace), "explain")

    # ------------------------------------------------------------ optimize
    def optimize(self, preloaded: bool = False) -> Iterator[dict]:
        """Propose efficiency changes one at a time and let the sandbox decide which ones are kept."""
        ws = self.ws
        yield from self.perceive(preloaded)
        analysis, trace = ws.last_analysis, ws.last_trace
        if not analysis["ok"] or trace is None or trace["status"] not in ("ok", "step_limit", "timeout"):
            self.step = 2
            yield self.thought("Planner", "The program does not run correctly yet. Making a broken program "
                                          "faster is pointless, so I repair it first.")
            yield from self.debug(preloaded=True)
            return
        self.step = 2
        if trace["status"] != "ok":
            yield self.thought("Planner", "The step-by-step trace was cut off, but that only means the program does "
                                          "a lot of work - which is what I am here to reduce. I measure the whole "
                                          "run separately, without recording every step.")
        findings = advisor.suggest(ws.code)
        first_seen = {(f.id, f.title): f for f in findings}   # line numbers as in the learner's own code
        auto = [f for f in findings if f.rewrite]
        if not findings:
            yield self.thought("Optimizer", "I looked for the constructs that usually waste time - repeated "
                                            "scans of a list, removals from the front of a list, recursion that "
                                            "repeats itself, work redone inside a loop - and found none.")
        for f in findings:
            yield self.ev("thought", "Optimizer", evidence=True,
                          text=f"Line {f.line}: {f.title}. Now {f.now}; could be {f.better}.")
        code, kept, rejected = ws.code, [], []
        self.step = 3
        if auto:
            yield self.thought("Planner", f"{len(auto)} of these I can rewrite myself. A rewrite only counts if "
                                          f"the program still prints exactly the same, so each one is tested.")
        for _ in range(MAX_SPEEDUPS):
            pending = [f for f in advisor.suggest(code) if f.rewrite and (f.id, f.title) not in rejected]
            if not pending:
                break
            finding = pending[0]
            candidate = finding.rewrite(code)
            if candidate is None:
                rejected.append((finding.id, finding.title))
                continue
            yield self.thought("Optimizer", f"Trying: {finding.change}")
            self.rounds += 1
            yield from self.use("Verifier", "test_speedup", code=candidate,
                                explanation=f"{finding.title}: {finding.now} → {finding.better}")
            ok, summary, data = self.result
            if data.get("passed"):
                self.step = 4
                kept.append({"finding": first_seen.get((finding.id, finding.title), finding).public(),
                             "verdict": data["verdict"]})
                code = candidate
                yield self.thought("Verifier", f"Kept: {data['verdict']}.")
            else:
                rejected.append((finding.id, finding.title))
                yield self.thought("Verifier", f"Rejected: {data.get('verdict', summary)}. I leave that part as it was.")
        if ws.speedup and not ws.speedup["verified"]:
            ws.speedup = None  # nothing passed: there is no faster version to show
        after = None
        if kept:
            self.step = 4
            yield from self.use("Analyzer", "analyze_code", code=code)
            after = ws.last_analysis
        remaining = [f.public() for f in advisor.suggest(code) if not f.rewrite or (f.id, f.title) in rejected]
        self.step = 5
        yield self.final(tutor.optimize_report(source=ws.code, analysis=analysis, trace=trace, kept=kept,
                                               remaining=remaining, speedup=ws.speedup, after=after), "optimize")

    # ----------------------------------------------------------------- ask
    @staticmethod
    def is_whatif(question: str) -> bool:
        return bool(re.search(r"\bwhat\s+if\b|\bwhat\s+happens\s+if\b|\bsuppose\b|\binstead\b",
                              question.lower()))

    def ask(self, preloaded: bool = False) -> Iterator[dict]:
        ws = self.ws
        yield from self.perceive(preloaded)
        analysis = ws.last_analysis
        if not analysis["ok"]:
            yield from self.debug(preloaded=True)
            return
        trace = ws.last_trace
        index = SourceIndex(ws.code)
        q = self.question.lower()
        known = {ch["name"] for s in trace["steps"] for ch in s["changes"]}
        quoted = re.findall(r"`([^`]+)`", self.question)
        mentioned = [w for w in quoted + re.findall(r"[A-Za-z_]\w*", self.question) if w in known]
        line = re.search(r"\bline\s+(\d+)", q)
        self.step = 2
        if re.search(r"complex|big.?o|efficien|fast|slow|optimi", q):
            yield self.thought("Tutor", "This is a question about efficiency: the static complexity "
                                        "estimate plus the measured step count answer it.")
            answer = tutor.complexity_story(analysis, trace)
        elif line and int(line.group(1)) <= len(index.lines):
            n = int(line.group(1))
            hits = [s["i"] for s in trace["steps"] if s["line"] == n]
            yield self.thought("Tutor", f"The question is about line {n}; I look at the steps where "
                                        f"that line executed.")
            if hits:
                yield from self.use("Tutor", "inspect_steps", start=hits[0], end=hits[0] + 3)
            answer = tutor.line_story(index, trace, n)
        elif mentioned:
            name = mentioned[0]
            yield self.thought("Tutor", f"The question is about `{name}`; its full history in the "
                                        f"trace is the evidence I need.")
            yield from self.use("Tutor", "variable_history", name=name)
            answer = tutor.variable_story(trace, name, ws.code)
        elif re.search(r"how many|iterat|times|loop", q):
            yield self.thought("Tutor", "Iteration counts come straight from the trace.")
            answer = tutor.loops_story(trace, index)
        elif re.search(r"output|print|display|show", q):
            yield self.thought("Tutor", "I match every piece of output to the line that printed it.")
            answer = tutor.output_story(trace, index)
        elif re.search(r"recurs|call|stack|function|return", q):
            yield self.thought("Tutor", "I count the calls and returns recorded in the trace.")
            answer = tutor.calls_story(trace)
        else:
            yield self.thought("Tutor", "I cannot map this question to a specific variable, line or "
                                        "measurement, so I answer with the full grounded explanation. "
                                        "An LLM brain can answer free-form questions.")
            answer = tutor.explain_program(ws.code, analysis, trace)
        self.step = 3
        yield self.final(answer, "ask")

    # -------------------------------------------------------------- whatif
    def parse_change(self) -> tuple[str | None, str | None, str] | None:
        """Turn 'what if x = 20' into (modified code, modified stdin, description)."""
        ws = self.ws
        text = self.question.strip().rstrip("?.! ")
        text = re.sub(r"^(what\s+(happens\s+)?if|suppose|if)\s+", "", text, flags=re.I)
        text = re.sub(r"^(i\s+|we\s+)?(change[ds]?|set|make|replace)\s+", "", text, flags=re.I)
        text = text.replace("`", "")
        m = re.match(r"(?:the\s+)?line\s+(\d+)\s*(?:is|was|to|with|becomes|=|:)\s*(.+)$", text, re.I)
        lines = ws.code.split("\n")
        if m and 0 < int(m.group(1)) <= len(lines):
            n = int(m.group(1))
            pad = lines[n - 1][: len(lines[n - 1]) - len(lines[n - 1].lstrip())]
            lines[n - 1] = pad + m.group(2).strip()
            return "\n".join(lines), None, f"line {n} becomes `{m.group(2).strip()}`"
        m = re.match(r"(?:the\s+)?(?:input|stdin)\s*(?:is|was|=|to|were|of)\s*(.+)$", text, re.I)
        if m:
            value = m.group(1).strip().strip("'\"")
            return None, value.replace(",", "\n"), f"the input becomes `{value}`"
        m = re.match(r"(?:the\s+)?(?:variable\s+)?([A-Za-z_]\w*)\s*(?:=|is|was|were|to|equals|"
                     r"starts\s+(?:at|with|from)|becomes)\s*(.+)$", text, re.I)
        if not m:
            return None
        name, value = m.group(1), m.group(2).strip()
        try:
            tree = ast.parse(ws.code)
        except SyntaxError:
            return None
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Assign) and len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name) and node.targets[0].id == name):
                continue
            reads_input = any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                              and n.func.id == "input" for n in ast.walk(node.value))
            if reads_input:
                before = sum(1 for n in ast.walk(tree) if isinstance(n, ast.Call)
                             and isinstance(n.func, ast.Name) and n.func.id == "input"
                             and n.lineno < node.lineno)
                given = ws.stdin.splitlines()
                while len(given) <= before:
                    given.append("")
                given[before] = value.strip("'\"")
                return None, "\n".join(given), f"the input for `{name}` becomes `{value}`"
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str) \
                    and not re.match(r"""^['"].*['"]$""", value):
                value = repr(value)
            return replace_node(ws.code, node.value, value), None, \
                f"`{name}` starts as `{value}` (line {node.lineno})"
        return None

    def whatif(self) -> Iterator[dict]:
        ws = self.ws
        yield self.ev("plan", "Planner", goal="whatif", steps=PLANS["whatif"])
        yield from self.use("Tracer", "run_program", code="", stdin="")
        self.step = 1
        change = self.parse_change()
        if change is None:
            yield self.thought("Planner", "I could not turn the request into a concrete change.")
            yield self.final(
                "### What-if experiment\n\nI could not work out which change to try. The rule-based "
                "agent understands requests such as:\n\n- `what if x = 20`\n- `what if line 3 is x = x * i`\n"
                "- `what if the input is 7`\n\nAn LLM brain can interpret free-form what-if questions.",
                "whatif")
            return
        code, stdin, description = change
        yield self.thought("Planner", f"Experiment: {description}. I run the changed version and "
                                      f"compare it with the original run.")
        self.step = 2
        yield from self.use("Tracer", "compare_runs", code=code or "", stdin=stdin or "")
        self.step = 3
        ok, _, data = self.result
        answer = tutor.whatif_report(data, description) if ok else \
            "### What-if experiment\n\nThe comparison could not be run."
        yield self.final(answer, "whatif", whatif=ws.whatif and {
            "code": ws.whatif["code"], "stdin": ws.whatif["stdin"], "diff": ws.whatif["diff"]})

    # ----------------------------------------------------- other languages
    def other_language(self) -> Iterator[dict]:
        ws = self.ws
        yield self.ev("plan", "Planner", goal=self.goal,
                      steps=["Compile and run the program", "Report what the toolchain says"])
        yield from self.use("Tracer", "run_program", code="", stdin="")
        _, _, data = self.result
        self.step = 1
        md = [f"### {ws.language} run: {data.get('status')}"]
        if data.get("stdout"):
            md.append("**Output**\n\n```\n" + data["stdout"].strip() + "\n```")
        if data.get("diagnostics"):
            md.append("**Compiler / runtime messages**")
            md.append("\n".join(f"- line {d['line']}: {d['severity']} - {d['message']}"
                                for d in data["diagnostics"]))
        elif data.get("stderr"):
            md.append("```\n" + data["stderr"].strip()[:800] + "\n```")
        md.append("The rule-based agent reasons deeply about **Python** (tracing, diagnosis, verified "
                  "repair). For this language it can run the code and show the toolchain's messages; "
                  "select an LLM brain for explanations and fixes.")
        yield self.final("\n\n".join(md), self.goal)
