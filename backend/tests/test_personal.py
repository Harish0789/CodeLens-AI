"""Exercise the personal API without contacting or billing a provider."""
import io
import json
from urllib.error import HTTPError

import pytest

from app import main
from app.agents import personal
from app.agents.runner import run_agent


@pytest.mark.parametrize("base", ["http://plain.example", "https://user@host.example",
                                  "https://host.example?key=abc", "https://host.example/#oops",
                                  "https://host.example/v1/chat/completions", "file:///tmp/data"])
def test_provider_validates_base(base):
    with pytest.raises(ValueError):
        personal.Provider(base, "demo", "test-token")


def test_personal_completion(monkeypatch):
    provider = personal.Provider("https://example.org/v1/", "demo", "test-token")
    assert "test-token" not in repr(provider)

    class Connection:
        def open(self, req, timeout):
            assert req.full_url == "https://example.org/v1/chat/completions"
            assert req.get_header("Authorization") == "Bearer test-token"
            assert b"test-token" not in req.data
            assert json.loads(req.data)["model"] == "demo"
            return io.BytesIO(b'{"choices":[{"message":{"content":"Try this test-token"}}]}')

    monkeypatch.setattr(personal, "build_opener", lambda handler: Connection())
    events = list(run_agent(code="raise Exception()", goal="optimize", brain="personal",
                            provider=provider, record=False))
    assert "test-token" not in str(events)
    assert events[-1]["answer"] == "Try this [redacted]"
    assert events[-1]["stats"]["executions"] == 0
    assert events[-1]["brain"] == "personal"


def test_missing_key():
    req = main.AgentRequest(code="x=1", brain="personal", provider_url="https://example.org", provider_model="demo")
    with pytest.raises(main.HTTPException) as exc:
        main.agent_run(req, main.Request({"type": "http", "headers": []}))
    assert exc.value.status_code == 400


def test_provider_errors_never_return_provider_body(monkeypatch):
    class Connection:
        def open(self, req, timeout):
            raise HTTPError(req.full_url, 401, "test-token", {}, io.BytesIO(b"test-token"))

    monkeypatch.setattr(personal, "build_opener", lambda handler: Connection())
    provider = personal.Provider("https://example.org/v1", "demo", "test-token")
    events = list(run_agent(code="pass", brain="personal", provider=provider, record=False))
    assert "test-token" not in str(events)
    assert events[-1]["type"] == "error"
    assert "401" in events[-1]["message"]
