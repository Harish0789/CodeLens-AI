"""Checks for clean installations and safe defaults."""
import asyncio

from app import config, main
from app.execution import runners, trace


def test_automatic_mode_is_offline_by_default(monkeypatch):
    monkeypatch.delenv("CODELENS_BRAIN", raising=False)
    monkeypatch.setattr(config, "claude_configured", lambda: True)
    assert config.resolve_brain("auto") == "offline"
    assert config.resolve_brain("claude") == "claude"


def test_setup_distinguishes_run_only_from_missing(monkeypatch):
    monkeypatch.setattr(runners.shutil, "which", lambda tool: None if tool == "javac" else tool)
    monkeypatch.setattr(trace, "tracer_for", lambda lang: None if lang in ("c", "cpp") else True)
    languages = {x["id"]: x for x in runners.available_languages()}
    assert languages["cpp"]["available"] and not languages["cpp"]["trace"]
    assert "GDB" in languages["c"]["hint"]
    assert not languages["java"]["available"]
    assert "javac" in languages["java"]["hint"]
    assert languages["python"]["trace"] and not languages["python"]["hint"]


def test_reject_unrelated_browser_origins():
    async def run(request):
        return main.JSONResponse({"ok": True})

    def check(origin):
        headers = [(b"host", b"127.0.0.1:8000"), (b"origin", origin)]
        request = main.Request({"type": "http", "path": "/", "headers": headers})
        return asyncio.run(main.local_browser_only(request, run))

    assert check(b"http://127.0.0.1:8000").headers["cache-control"] == "no-cache"
    assert check(b"http://localhost:5173").status_code == 200
    assert check(b"https://example.org").status_code == 403
    assert check(b"null").status_code == 403
