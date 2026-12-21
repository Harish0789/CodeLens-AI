"""Entry point for one agent run: choose a brain, stream its events, record the outcome."""
from __future__ import annotations

import time
import uuid
from typing import Iterator

from .. import config
from ..evaluation import store
from .claude_brain import BrainError, ClaudeAgent
from .local_brain import LocalAgent
from .personal import Provider
from .offline import LABEL as OFFLINE_LABEL
from .offline import OfflineAgent
from .workspace import Workspace, normalise_output

GOALS = ("auto", "explain", "debug", "ask", "whatif", "optimize")


def _label(brain: str) -> str:
    return {"personal": "My API", "offline": OFFLINE_LABEL, "claude": f"Claude ({config.claude_model()})",
            "local": f"Local LLM ({config.local_model()})"}[brain]


def _make(brain: str, ws: Workspace, goal: str, question: str):
    if brain == "claude":
        return ClaudeAgent(ws, goal, question)
    if brain == "local":
        return LocalAgent(ws, goal, question)
    return OfflineAgent(ws, goal, question)


def _was_faulty(ws: Workspace) -> bool:
    if ws.analysis is not None and not ws.analysis.get("ok", True):
        return True
    if ws.trace is None:
        return False
    if ws.trace["status"] != "ok":
        return True
    return ws.expected_output is not None and \
        normalise_output(ws.trace["stdout"]) != normalise_output(ws.expected_output)


def run_agent(*, code: str, stdin: str = "", language: str = "python", goal: str = "auto",
              question: str = "", expected_output: str | None = None,
              brain: str = "auto", record: bool = True, seed: int | None = None,
              files: dict | None = None, provider: Provider | None = None) -> Iterator[dict]:
    """Yield the agent's events; the last one is ``final`` (or ``error``).

    ``record=False`` keeps benchmark runs out of the learner-facing metrics.
    """
    goal = goal if goal in GOALS else "auto"
    expected = expected_output if expected_output and expected_output.strip() else None
    chosen = "personal" if provider and brain == "personal" else config.resolve_brain(brain)
    run_id = uuid.uuid4().hex[:12]
    started = time.perf_counter()

    def workspace() -> Workspace:
        return Workspace(code=code, stdin=stdin, language=language, expected_output=expected, seed=seed,
                         files=files or None)

    ws = workspace()
    yield {"type": "start", "run_id": run_id, "brain": chosen, "brain_label": _label(chosen),
           "requested": brain, "goal": goal}
    final = None
    try:
        try:
            events = (provider.answer(ws, goal, question) if chosen == "personal"
                      else _make(chosen, ws, goal, question).run())
            for event in events:
                if event["type"] == "error":
                    yield event
                    return
                if event["type"] == "final":
                    final = event
                else:
                    yield event
        except BrainError as exc:
            if chosen == "offline":
                raise
            yield {"type": "notice", "agent": "Planner",
                   "text": f"{exc} Continuing with the rule-based agent instead."}
            chosen, ws, final = "offline", workspace(), None
            for event in OfflineAgent(ws, goal, question).run():
                if event["type"] == "final":
                    final = event
                else:
                    yield event
    except Exception as exc:  # noqa: BLE001 - the stream must always end with a message
        if chosen == "personal":
            yield {"type": "error", "message": "The provider request failed. Check your API settings."}
            return
        yield {"type": "error", "message": f"The agent stopped unexpectedly: {type(exc).__name__}: {exc}"}
        return
    if final is None:
        yield {"type": "error", "message": "The agent finished without producing an answer."}
        return

    # An LLM that could not get a fix past the sandbox hands over to the rule-based
    # agent, so a debugging run never ends worse than the offline baseline.
    wants_fix = final.get("goal", goal) in ("debug", "auto")
    if chosen in ("local", "claude") and wants_fix and language == "python" and _was_faulty(ws) \
            and not final["verified"]:
        yield {"type": "notice", "agent": "Planner",
               "text": "The language model did not produce a fix that passes the sandbox. "
                       "The rule-based agent now tries its own repair strategies."}
        backup_ws, backup = workspace(), None
        try:
            for event in OfflineAgent(backup_ws, "debug", question).run():
                if event["type"] == "final":
                    backup = event
                else:
                    yield event
        except Exception:  # noqa: BLE001 - the model's answer still stands
            backup = None
        if backup is not None and backup["verified"]:
            backup["answer"] += ("\n\n### What the language model said\n\n" + final["answer"]
                                 + "\n\n*Its proposed fix did not pass the sandbox, so the verified "
                                   "fix above comes from the rule-based agent.*")
            backup["stats"]["tool_calls"] += final["stats"]["tool_calls"]
            backup["stats"]["executions"] += final["stats"]["executions"]
            final, ws = backup, backup_ws
        else:
            final["fix"] = None  # nothing verified: do not present a broken candidate as a fix

    # The same safety net for optimisation: a language model that did not get a faster version
    # past the sandbox hands over to the rule-based optimiser.
    improved = (final.get("optimization") or {}).get("verified")
    if chosen in ("local", "claude") and final.get("goal", goal) == "optimize" and language == "python" and not improved:
        backup_ws, backup = workspace(), None
        try:
            for event in OfflineAgent(backup_ws, "optimize", question).run():
                if event["type"] == "final":
                    backup = event
                else:
                    yield event
        except Exception:  # noqa: BLE001 - the model's answer still stands
            backup = None
        if backup is not None and (backup.get("optimization") or {}).get("verified"):
            backup["answer"] += "\n\n### What the language model said\n\n" + final["answer"]
            backup["stats"]["tool_calls"] += final["stats"]["tool_calls"]
            backup["stats"]["executions"] += final["stats"]["executions"]
            final, ws = backup, backup_ws
        else:
            final["optimization"] = None  # nothing verified: do not present an untested rewrite

    duration = round((time.perf_counter() - started) * 1000)
    faulty = _was_faulty(ws)
    final.update(run_id=run_id, brain=chosen, brain_label=_label(chosen), duration_ms=duration,
                 faulty=faulty)
    if record:
        store.record_agent_run(run_id=run_id, goal=final.get("goal", goal), brain=chosen,
                               language=language, faulty=faulty, verified=final["verified"],
                               tool_calls=final["stats"]["tool_calls"],
                               executions=final["stats"]["executions"],
                               rounds=final["stats"]["rounds"], duration_ms=duration)
    yield final
