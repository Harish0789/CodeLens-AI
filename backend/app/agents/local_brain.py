"""Local-LLM brain: a ReAct agent for any OpenAI-compatible chat endpoint.

Built for models that run on the learner's own machine through Ollama (the
default is ``llama3``), and equally usable with any other server that speaks
the ``/chat/completions`` protocol.  Because small models often lack native
tool calling, the agent uses the classic ReAct protocol instead: the model
replies with one JSON object per turn - either an action (tool + arguments)
or the final answer - and receives the observation as the next message.

Two safeguards keep a weak model honest: the first two observations (static
analysis and a real execution) are gathered before the model speaks, and any
corrected program it puts in its answer is executed by the Verifier.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import Iterator

from .. import config
from .claude_brain import TOOL_ROLE, BrainError
from .prompts import REACT_SYSTEM, task_message
from .workspace import Workspace, call_tool

MAX_TURNS = 7
REQUEST_TIMEOUT = 240
OBSERVATION_LIMIT = 3200


def parse_action(text: str) -> dict | None:
    """Extract the JSON object from a model reply (tolerates code fences and chatter)."""
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(text[start:end + 1], strict=False)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def last_code_block(markdown: str) -> str | None:
    blocks = re.findall(r"```(?:python|py)?\s*\n(.*?)```", markdown, flags=re.S)
    return blocks[-1].strip() + "\n" if blocks else None


class LocalAgent:
    def __init__(self, ws: Workspace, goal: str, question: str = ""):
        self.ws = ws
        self.goal = goal
        self.question = question.strip()
        self.model = config.local_model()
        self.turns = 0
        self.last: tuple[bool, str, dict] = (False, "", {})

    def chat(self, messages: list[dict]) -> str:
        body = json.dumps({"model": self.model, "messages": messages, "temperature": 0.2,
                           "stream": False, "response_format": {"type": "json_object"}}).encode("utf-8")
        request = urllib.request.Request(config.local_url() + "/chat/completions", data=body,
                                         headers={"Content-Type": "application/json"})
        if config.local_key():
            request.add_header("Authorization", "Bearer " + config.local_key())
        try:
            with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
                payload = json.load(response)
            return payload["choices"][0]["message"]["content"] or ""
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:200]
            raise BrainError(f"The local model server answered with an error ({exc.code}): {detail}") from exc
        except (urllib.error.URLError, OSError) as exc:
            raise BrainError(f"Could not reach the local model server at {config.local_url()}.") from exc
        except (KeyError, IndexError, ValueError) as exc:
            raise BrainError("The local model server sent a reply in an unexpected format.") from exc

    def tool(self, seq: int, name: str, args: dict) -> Iterator[dict]:
        role = TOOL_ROLE.get(name, "Agent")
        call_id = f"call_{seq}"
        yield {"type": "tool_call", "agent": role, "id": call_id, "tool": name, "args": args}
        self.last = call_tool(self.ws, name, args)
        ok, summary, data = self.last
        yield {"type": "tool_result", "agent": role, "id": call_id, "tool": name,
               "ok": ok, "summary": summary, "data": data}

    def run(self) -> Iterator[dict]:
        ws = self.ws
        seq = 0
        observations = []
        for name in ("analyze_code", "run_program"):
            if name == "run_program" and ws.last_analysis and not ws.last_analysis["ok"]:
                break  # nothing can run until the syntax error is fixed
            seq += 1
            args = {"code": ""} if name == "analyze_code" else {"code": "", "stdin": ""}
            yield from self.tool(seq, name, args)
            observations.append(f"Observation from {name}:\n"
                                + json.dumps(self.last[2], ensure_ascii=False)[:OBSERVATION_LIMIT])
        messages = [
            {"role": "system", "content": REACT_SYSTEM},
            {"role": "user", "content": task_message(ws, self.goal, self.question)
             + "\n\nTwo tools were already run for you.\n\n" + "\n\n".join(observations)
             + "\n\nReply with your next JSON object."},
        ]
        answer = ""
        retried = False
        for turn in range(MAX_TURNS):
            self.turns = turn + 1
            raw = self.chat(messages)
            action = parse_action(raw)
            if action is None or not ({"action", "final_answer"} & set(action)):
                if retried:
                    raise BrainError(f"The local model `{self.model}` did not follow the action format.")
                retried = True
                messages += [{"role": "assistant", "content": raw},
                             {"role": "user", "content": "That was not a valid reply. Answer with one JSON "
                                                         "object containing either \"action\" and \"args\", "
                                                         "or \"final_answer\"."}]
                continue
            thought = str(action.get("thought", "")).strip()
            if thought:
                yield {"type": "thought", "agent": self.model, "text": thought}
            if action.get("final_answer"):
                answer = str(action["final_answer"]).strip()
                break
            seq += 1
            args = action.get("args") if isinstance(action.get("args"), dict) else {}
            yield from self.tool(seq, str(action["action"]), args)
            last_turn = turn == MAX_TURNS - 2
            messages += [
                {"role": "assistant", "content": json.dumps(action, ensure_ascii=False)},
                {"role": "user", "content": "Observation:\n"
                 + json.dumps(self.last[2], ensure_ascii=False)[:OBSERVATION_LIMIT]
                 + ("\n\nThis was the last tool call available. Reply with final_answer now."
                    if last_turn else "\n\nReply with your next JSON object.")},
            ]
        if not answer:
            raise BrainError(f"The local model `{self.model}` did not reach a final answer.")

        # Never show a fix the sandbox has not executed.
        proposed = last_code_block(answer)
        if proposed and not (ws.fix and ws.fix["verified"]) and proposed.strip() != ws.code.strip():
            seq += 1
            yield {"type": "thought", "agent": "Verifier",
                   "text": "The answer contains a corrected program that was never executed. "
                           "I run it before it is shown as a fix."}
            yield from self.tool(seq, "test_fix", {"code": proposed, "explanation": "Fix proposed in the answer"})
        fix = ws.fix
        speedup = ws.speedup if ws.speedup and ws.speedup["verified"] else None
        yield {"type": "final", "agent": self.model, "goal": self.goal, "answer": answer,
               "fix": fix, "verified": bool(fix and fix["verified"]), "rules": [], "patches": [],
               "optimization": speedup,
               "whatif": ws.whatif and {"code": ws.whatif["code"], "stdin": ws.whatif["stdin"],
                                        "diff": ws.whatif["diff"]},
               "stats": {"tool_calls": ws.tool_calls, "executions": ws.executions, "rounds": self.turns,
                         "rules_fired": 0, "candidates_searched": 0}}
