"""Learning / Evaluation module - persistent measurements (SQLite).

Records what is needed to report the evaluation metrics of the project:
tracing accuracy and time-to-answer (quizzes), debugging success (agent runs
on faulty programs), and perceived usefulness of the AI (learner ratings).
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time

from ..config import DATA_DIR

DB_PATH = DATA_DIR / "codelens.db"
_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_runs (
    id TEXT PRIMARY KEY, created REAL, goal TEXT, brain TEXT, language TEXT,
    faulty INTEGER, verified INTEGER, tool_calls INTEGER, executions INTEGER,
    rounds INTEGER, duration_ms REAL, rating INTEGER);
CREATE TABLE IF NOT EXISTS quiz_attempts (
    id TEXT PRIMARY KEY, created REAL, total INTEGER, correct INTEGER,
    duration_ms REAL, kinds TEXT);
CREATE TABLE IF NOT EXISTS program_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, created REAL, language TEXT,
    status TEXT, error_type TEXT, steps INTEGER);
"""


def _connect() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def _write(sql: str, params: tuple) -> None:
    with _lock:
        conn = _connect()
        try:
            conn.execute(sql, params)
            conn.commit()
        finally:
            conn.close()


def record_agent_run(*, run_id: str, goal: str, brain: str, language: str, faulty: bool,
                     verified: bool, tool_calls: int, executions: int, rounds: int,
                     duration_ms: float) -> None:
    _write("INSERT OR REPLACE INTO agent_runs VALUES (?,?,?,?,?,?,?,?,?,?,?,NULL)",
           (run_id, time.time(), goal, brain, language, int(faulty), int(verified),
            tool_calls, executions, rounds, duration_ms))


def record_rating(run_id: str, rating: int) -> bool:
    rating = max(1, min(5, int(rating)))
    with _lock:
        conn = _connect()
        try:
            cur = conn.execute("UPDATE agent_runs SET rating = ? WHERE id = ?", (rating, run_id))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def record_quiz(*, quiz_id: str, total: int, correct: int, duration_ms: float, kinds: list[str]) -> None:
    _write("INSERT OR REPLACE INTO quiz_attempts VALUES (?,?,?,?,?,?)",
           (quiz_id, time.time(), total, correct, duration_ms, json.dumps(kinds)))


def record_program_run(*, language: str, status: str, error_type: str | None, steps: int) -> None:
    _write("INSERT INTO program_runs (created, language, status, error_type, steps) VALUES (?,?,?,?,?)",
           (time.time(), language, status, error_type, steps))


def _pct(part: float, whole: float) -> float | None:
    return round(100 * part / whole, 1) if whole else None


def metrics() -> dict:
    with _lock:
        conn = _connect()
        try:
            runs = conn.execute(
                "SELECT COUNT(*) n, SUM(status != 'ok') failed, AVG(steps) steps FROM program_runs").fetchone()
            errors = conn.execute(
                "SELECT error_type, COUNT(*) n FROM program_runs WHERE error_type IS NOT NULL "
                "GROUP BY error_type ORDER BY n DESC LIMIT 6").fetchall()
            agent = conn.execute(
                "SELECT COUNT(*) n, SUM(faulty) faulty, SUM(faulty AND verified) fixed, "
                "AVG(duration_ms) duration, AVG(tool_calls) tools, AVG(rating) rating, "
                "COUNT(rating) rated FROM agent_runs").fetchone()
            by_brain = conn.execute(
                "SELECT brain, COUNT(*) n, SUM(faulty) faulty, SUM(faulty AND verified) fixed, "
                "AVG(duration_ms) duration FROM agent_runs GROUP BY brain").fetchall()
            quiz = conn.execute(
                "SELECT COUNT(*) n, SUM(total) total, SUM(correct) correct, SUM(duration_ms) ms "
                "FROM quiz_attempts").fetchone()
            recent = conn.execute(
                "SELECT total, correct FROM quiz_attempts ORDER BY created DESC LIMIT 12").fetchall()
        finally:
            conn.close()
    faulty, fixed = agent["faulty"] or 0, agent["fixed"] or 0
    total_q, correct_q = quiz["total"] or 0, quiz["correct"] or 0
    return {
        "programs": {"runs": runs["n"], "failed": runs["failed"] or 0,
                     "avg_steps": round(runs["steps"] or 0, 1),
                     "errors": [{"type": r["error_type"], "count": r["n"]} for r in errors]},
        "agent": {"runs": agent["n"], "faulty": faulty, "fixed": fixed,
                  "debugging_success": _pct(fixed, faulty),
                  "avg_duration_ms": round(agent["duration"] or 0),
                  "avg_tool_calls": round(agent["tools"] or 0, 1),
                  "usefulness": round(agent["rating"], 2) if agent["rating"] else None,
                  "ratings": agent["rated"],
                  "by_brain": [{"brain": r["brain"], "runs": r["n"], "faulty": r["faulty"] or 0,
                                "fixed": r["fixed"] or 0,
                                "success": _pct(r["fixed"] or 0, r["faulty"] or 0),
                                "avg_duration_ms": round(r["duration"] or 0)} for r in by_brain]},
        "quiz": {"attempts": quiz["n"], "questions": total_q, "correct": correct_q,
                 "tracing_accuracy": _pct(correct_q, total_q),
                 "avg_seconds_per_question": round((quiz["ms"] or 0) / 1000 / total_q, 1) if total_q else None,
                 "recent": [_pct(r["correct"], r["total"]) for r in reversed(recent)]},
    }
