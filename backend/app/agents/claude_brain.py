"""Claude brain: a tool-using agent on the Anthropic Messages API.

Claude decides which tool to call next (analyse, execute, inspect the trace,
test a fix, run a what-if experiment), reads each observation and keeps going
until it can answer from evidence.  The loop is written by hand so that every
thought, tool call and observation can be streamed to the interface.
"""
from __future__ import annotations

import json
from typing import Iterator

import anthropic

from .. import config
from .prompts import SYSTEM, anthropic_tools, task_message
from .workspace import Workspace, call_tool

MAX_TURNS = 14
FALLBACK_BETA = "server-side-fallback-2026-07-01"
TOOL_ROLE = {"analyze_code": "Analyzer", "run_program": "Tracer", "inspect_steps": "Investigator",
             "variable_history": "Investigator", "test_fix": "Verifier", "compare_runs": "Tracer"}


class BrainError(RuntimeError):
    """An LLM brain could not run; the message is safe to show to the learner."""


class ClaudeAgent:
    def __init__(self, ws: Workspace, goal: str, question: str = ""):
        self.ws = ws
        self.goal = goal
        self.question = question.strip()
        self.model = config.claude_model()
        self.usage = {"input_tokens": 0, "output_tokens": 0}
        self.turns = 0

    def request(self, client: anthropic.Anthropic, messages: list) -> anthropic.types.beta.BetaMessage:
        params = dict(
            model=self.model,
            max_tokens=16000,
            system=[{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
            tools=anthropic_tools(),
            thinking={"type": "adaptive", "display": "summarized"},
            output_config={"effort": config.claude_effort()},
            messages=messages,
        )
        if "haiku" not in self.model:  # Haiku has no server-side refusal fallback
            params.update(betas=[FALLBACK_BETA], fallbacks="default")
        try:
            return client.beta.messages.create(**params)
        except anthropic.AuthenticationError as exc:
            raise BrainError("The Anthropic API key was rejected - check ANTHROPIC_API_KEY in backend/.env.") from exc
        except anthropic.PermissionDeniedError as exc:
            raise BrainError(f"This API key may not use {self.model}.") from exc
        except anthropic.NotFoundError as exc:
            raise BrainError(f"The model `{self.model}` was not found - check CODELENS_CLAUDE_MODEL.") from exc
        except anthropic.RateLimitError as exc:
            raise BrainError("The Anthropic API rate limit was reached.") from exc
        except anthropic.APIStatusError as exc:
            raise BrainError(f"The Anthropic API returned an error ({exc.status_code}): {exc.message}") from exc
        except anthropic.APIConnectionError as exc:
            raise BrainError("Could not reach the Anthropic API - check the internet connection.") from exc

    def run(self) -> Iterator[dict]:
        ws = self.ws
        try:
            client = anthropic.Anthropic()
        except anthropic.AnthropicError as exc:
            raise BrainError("No Anthropic credentials are configured.") from exc
        messages: list = [{"role": "user", "content": task_message(ws, self.goal, self.question)}]
        seq = 0
        answer = ""
        for turn in range(MAX_TURNS + 1):
            self.turns = turn + 1
            response = self.request(client, messages)
            self.usage["input_tokens"] += response.usage.input_tokens
            self.usage["output_tokens"] += response.usage.output_tokens
            if response.stop_reason == "refusal":
                raise BrainError("Claude declined this request.")

            texts = []
            for block in response.content:
                if block.type == "thinking" and block.thinking.strip():
                    yield {"type": "thought", "agent": "Claude", "text": block.thinking.strip()}
                elif block.type == "text" and block.text.strip():
                    texts.append(block.text.strip())
            tool_uses = [b for b in response.content if b.type == "tool_use"]
            messages.append({"role": "assistant", "content": response.content})

            if response.stop_reason == "pause_turn":
                continue
            if response.stop_reason != "tool_use" or not tool_uses:
                answer = "\n\n".join(texts)
                if response.stop_reason == "max_tokens":
                    answer += "\n\n*(The answer was cut off because it reached the length limit.)*"
                break
            for text in texts:  # commentary written before the tool calls
                yield {"type": "thought", "agent": "Claude", "text": text}

            results = []
            for use in tool_uses:
                seq += 1
                call_id = f"call_{seq}"
                role = TOOL_ROLE.get(use.name, "Claude")
                args = use.input if isinstance(use.input, dict) else {}
                yield {"type": "tool_call", "agent": role, "id": call_id, "tool": use.name, "args": args}
                ok, summary, data = call_tool(ws, use.name, args)
                yield {"type": "tool_result", "agent": role, "id": call_id, "tool": use.name,
                       "ok": ok, "summary": summary, "data": data}
                results.append({"type": "tool_result", "tool_use_id": use.id,
                                "content": json.dumps(data, ensure_ascii=False), "is_error": not ok})
            if turn == MAX_TURNS - 1:
                results.append({"type": "text", "text": "That was the last tool call available. "
                                                        "Give your final answer now from the evidence you have."})
            messages.append({"role": "user", "content": results})
        if not answer:
            raise BrainError("Claude did not reach a final answer within the step limit.")

        fix = ws.fix
        speedup = ws.speedup if ws.speedup and ws.speedup["verified"] else None
        yield {"type": "final", "agent": "Claude", "goal": self.goal, "answer": answer,
               "fix": fix, "verified": bool(fix and fix["verified"]), "rules": [], "patches": [],
               "optimization": speedup,
               "whatif": ws.whatif and {"code": ws.whatif["code"], "stdin": ws.whatif["stdin"],
                                        "diff": ws.whatif["diff"]},
               "stats": {"tool_calls": ws.tool_calls, "executions": ws.executions, "rounds": self.turns,
                         "rules_fired": 0, "candidates_searched": 0, **self.usage}}
