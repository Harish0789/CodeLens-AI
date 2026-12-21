"""The agent: knowledge base, repair, the offline loop, and both LLM loops (mocked)."""
import json
from types import SimpleNamespace

import pytest

from app.agents import claude_brain, local_brain
from app.agents.knowledge import RULES, forward_chain
from app.agents.offline import OfflineAgent
from app.agents.workspace import Workspace, call_tool
from app.evaluation import quiz


def run(code, goal="debug", question="", stdin="", expected=None):
    ws = Workspace(code=code, stdin=stdin, expected_output=expected)
    events = list(OfflineAgent(ws, goal, question).run())
    return events, events[-1]


def test_forward_chaining_derives_a_strategy_and_records_the_rule():
    facts = {("error", "ZeroDivisionError"), ("divisor", "i"), ("divisor_is_loop_var", "i", 1),
             ("range_from_zero", 1)}
    firings = forward_chain(RULES, facts)
    assert ("strategy", "range_start_one", 90, 1) in facts
    assert ("strategy", "guard_divisor", 60, "i") in facts
    assert {f.rule.name for f in firings} == {"ZD1-loop-counter-starts-at-zero", "ZD3-divisor-is-zero"}


@pytest.mark.parametrize("code, fixed_line", [
    ("nums = [3, 5, 7]\nfor i in range(len(nums) + 1):\n    print(nums[i])\n", "for i in range(len(nums)):"),
    ("total = 0\nfor n in [1, 2, 3]:\n    total += n\nprint(totl)\n", "print(total)"),
    ("n = input()\nprint(n + 5)\n", "n = int(input())"),
    ("i = 0\nwhile i < 3:\n    print(i)\n", "    i += 1"),
    ("def fact(n):\n    return n * fact(n - 1)\nprint(fact(4))\n", "    if n <= 1:"),
    ("for i in range(3)\n    print(i)\n", "for i in range(3):"),
])
def test_debug_goal_produces_a_verified_minimal_fix(code, fixed_line):
    _, final = run(code, stdin="7")
    assert final["verified"] is True
    assert fixed_line in final["fix"]["code"].splitlines()
    assert any(row["op"] == "+" for row in final["fix"]["diff"])


def test_the_loop_goes_round_again_when_one_fix_exposes_another_bug():
    code = "nums = [1, 2, 3]\nfor i in range(len(nums) + 1)\n    print('n=' + nums[i])\n"
    events, final = run(code)
    assert final["verified"] and final["stats"]["rounds"] == 3
    assert len(final["patches"]) == 3
    assert "Problems met along the way" in final["answer"]
    assert [e["tool"] for e in events if e["type"] == "tool_call"].count("analyze_code") == 3


def test_logic_error_is_found_by_search_when_expected_output_is_given():
    code = "n = 5\nfact = 1\nfor i in range(1, n):\n    fact = fact * i\nprint(fact)\n"
    events, final = run(code, expected="120")
    assert final["verified"] and "range(1, n + 1)" in final["fix"]["code"]
    assert any(e["type"] == "search" and e["found"] for e in events)
    assert final["stats"]["candidates_searched"] > 0


def test_an_unfixable_bug_is_reported_without_a_fake_fix():
    _, final = run("def area(w, h):\n    return w * h\nprint(area(5))\n")
    assert final["verified"] is False and final["fix"] is None
    assert "could not construct a fix" in final["answer"]


def test_healthy_program_is_not_patched():
    _, final = run("print(sum([1, 2, 3]))\n")
    assert final["fix"] is None and "No bug found" in final["answer"]


def test_auto_goal_chooses_between_repair_and_explanation():
    _, broken = run("print(1 / 0)\n", goal="auto")
    _, healthy = run("x = 2\nprint(x * 3)\n", goal="auto")
    assert broken["goal"] == "debug" and healthy["goal"] == "explain"


def test_explanation_quotes_the_real_run():
    code = "n = int(input())\nfact = 1\nfor i in range(1, n + 1):\n    fact = fact * i\nprint(fact)\n"
    _, final = run(code, goal="explain", stdin="5")
    assert "computes the factorial" in final["answer"]
    assert "**5 iteration(s)**" in final["answer"] and "`120`" in final["answer"]


def test_questions_are_answered_from_the_trace():
    code = "x = 10\nfor i in range(3):\n    x = x + i\nprint(x)\n"
    _, about_var = run(code, goal="ask", question="Why is x 13 at the end?")
    assert "`10` → `11` → `13`" in about_var["answer"]
    _, about_line = run(code, goal="ask", question="What does line 3 do?")
    assert "### Line 3" in about_line["answer"]
    _, whatif = run(code, goal="ask", question="what if x = 100")
    assert whatif["goal"] == "whatif" and "`103`" in whatif["answer"]


def test_tools_reject_bad_calls_as_observations_not_crashes():
    ws = Workspace(code="print(1)\n")
    ok, _, data = call_tool(ws, "delete_everything", {})
    assert not ok and "unknown tool" in data["tool_error"]
    ok, _, data = call_tool(ws, "inspect_steps", {"start": 0, "end": 3})
    assert not ok and data["tool_error"] == "no trace available"
    ok, summary, _ = call_tool(ws, "run_program", {"code": "<program>"})  # placeholder -> learner's code
    assert ok and ws.trace["stdout"] == "1\n"


def test_quiz_answers_come_from_the_trace():
    made = quiz.generate("x = 10\nfor i in range(3):\n    x = x + i\nprint(x)\n")
    assert made["quiz_id"] and 1 <= len(made["questions"]) <= 5
    final_value = next(q for q in made["questions"] if q["kind"] == "final-value")
    graded = quiz.grade(made["quiz_id"], {str(final_value["id"]): final_value["options"].index("13")}, 1000)
    assert graded["results"][final_value["id"]]["correct"] is True
    assert quiz.grade(made["quiz_id"], {}, 0) is None  # a quiz can only be graded once


# ----------------------------------------------------------------- LLM loops
BUGGY = "nums = [3, 5, 7]\nfor i in range(len(nums) + 1):\n    print(nums[i])\n"
FIXED = "nums = [3, 5, 7]\nfor i in range(len(nums)):\n    print(nums[i])\n"


def test_local_llm_loop_calls_tools_and_verifies_the_fix(monkeypatch):
    replies = iter([
        json.dumps({"thought": "Check the loop variable.", "action": "variable_history", "args": {"name": "i"}}),
        "not json at all",
        json.dumps({"thought": "Off by one.", "action": "test_fix", "args": {"code": FIXED, "explanation": "range"}}),
        json.dumps({"thought": "Done.", "final_answer": "The loop ran one index too far."}),
    ])
    monkeypatch.setattr(local_brain.LocalAgent, "chat", lambda self, messages: next(replies))
    ws = Workspace(code=BUGGY)
    events = list(local_brain.LocalAgent(ws, "debug").run())
    tools = [e["tool"] for e in events if e["type"] == "tool_call"]
    assert tools == ["analyze_code", "run_program", "variable_history", "test_fix"]
    assert events[-1]["type"] == "final" and events[-1]["verified"] is True


def test_local_llm_answer_with_unexecuted_code_is_checked_by_the_verifier(monkeypatch):
    still_broken = BUGGY.replace("print(nums[i])", "print(nums[i] * 1)")
    answer = "Change the loop:\n```python\n" + still_broken + "```"
    monkeypatch.setattr(local_brain.LocalAgent, "chat",
                        lambda self, messages: json.dumps({"thought": "ok", "final_answer": answer}))
    ws = Workspace(code=BUGGY)
    final = list(local_brain.LocalAgent(ws, "debug").run())[-1]
    assert final["verified"] is False and ws.fix["verdict"].startswith("still fails")


def block(kind, **fields):
    return SimpleNamespace(type=kind, **fields)


class FakeClaude:
    """Stands in for anthropic.Anthropic: replays a scripted tool-use conversation."""

    def __init__(self):
        self.requests = []
        self.script = [
            SimpleNamespace(stop_reason="tool_use", usage=SimpleNamespace(input_tokens=10, output_tokens=5), content=[
                block("thinking", thinking="I should look at the real behaviour first."),
                block("tool_use", id="tu_1", name="run_program", input={"code": "", "stdin": ""})]),
            SimpleNamespace(stop_reason="tool_use", usage=SimpleNamespace(input_tokens=20, output_tokens=5), content=[
                block("text", text="The index goes one past the end. Testing a fix."),
                block("tool_use", id="tu_2", name="test_fix", input={"code": FIXED, "explanation": "range bound"})]),
            SimpleNamespace(stop_reason="end_turn", usage=SimpleNamespace(input_tokens=30, output_tokens=9), content=[
                block("text", text="### What went wrong\nThe loop used index 3.")]),
        ]
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **params):
        self.requests.append(params)
        return self.script[len(self.requests) - 1]


def test_claude_loop_feeds_tool_results_back_and_reports_the_verified_fix(monkeypatch):
    fake = FakeClaude()
    monkeypatch.setattr(claude_brain.anthropic, "Anthropic", lambda: fake)
    ws = Workspace(code=BUGGY)
    events = list(claude_brain.ClaudeAgent(ws, "debug").run())
    final = events[-1]
    assert final["verified"] is True and final["answer"].startswith("### What went wrong")
    assert final["stats"]["input_tokens"] == 60 and final["stats"]["tool_calls"] == 2
    assert [e["type"] for e in events[:3]] == ["thought", "tool_call", "tool_result"]

    first, second = fake.requests[0], fake.requests[1]
    assert first["model"] == "claude-opus-5-5" and first["fallbacks"] == "default"
    assert first["thinking"] == {"type": "adaptive", "display": "summarized"}
    assert all(tool["strict"] and tool["input_schema"]["additionalProperties"] is False for tool in first["tools"])
    # the assistant turn is echoed back unchanged, followed by one user turn holding the tool result
    assert second["messages"][1]["content"] is fake.script[0].content
    result = second["messages"][2]["content"][0]
    assert result["type"] == "tool_result" and result["tool_use_id"] == "tu_1" and result["is_error"] is False
    assert json.loads(result["content"])["error"]["type"] == "IndexError"


def test_claude_refusal_and_api_errors_become_brain_errors(monkeypatch):
    refusing = FakeClaude()
    refusing.script = [SimpleNamespace(stop_reason="refusal", usage=SimpleNamespace(input_tokens=1, output_tokens=0), content=[])]
    monkeypatch.setattr(claude_brain.anthropic, "Anthropic", lambda: refusing)
    with pytest.raises(claude_brain.BrainError):
        list(claude_brain.ClaudeAgent(Workspace(code=BUGGY), "debug").run())
