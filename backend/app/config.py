"""Runtime configuration, read from the environment and an optional backend/.env file."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
PROJECT_DIR = BACKEND_DIR.parent
DATA_DIR = Path(os.environ.get("CODELENS_DATA_DIR") or BACKEND_DIR / "data")
DATASET_DIR = PROJECT_DIR / "datasets"


def load_env_file(path: Path = BACKEND_DIR / ".env") -> None:
    """Minimal .env reader: KEY=VALUE lines; existing environment variables win."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip().strip('"').strip("'")
        if key.strip() and value and key.strip() not in os.environ:
            os.environ[key.strip()] = value


load_env_file()


def setting(name: str, default: str) -> str:
    return os.environ.get(name, default).strip() or default


def claude_model() -> str:
    return setting("CODELENS_CLAUDE_MODEL", "claude-opus-5-5")


def claude_effort() -> str:
    return setting("CODELENS_CLAUDE_EFFORT", "medium")


def local_url() -> str:
    return setting("CODELENS_LOCAL_URL", "http://127.0.0.1:11434/v1").rstrip("/")


def local_model() -> str:
    return setting("CODELENS_LOCAL_MODEL", "llama3")


def local_key() -> str:
    return os.environ.get("CODELENS_LOCAL_KEY", "").strip()


def preferred_brain() -> str:
    return setting("CODELENS_BRAIN", "offline").lower()


def claude_configured() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


def local_llm_status(timeout: float = 0.6) -> tuple[bool, str]:
    """Is the OpenAI-compatible endpoint reachable and does it serve the configured model?"""
    request = urllib.request.Request(local_url() + "/models")
    if local_key():
        request.add_header("Authorization", "Bearer " + local_key())
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            listed = [m.get("id", "") for m in json.load(response).get("data", [])]
    except (urllib.error.URLError, OSError, ValueError):
        return False, f"No model server answering at {local_url()} (start Ollama to use it)."
    wanted = local_model()
    if any(m == wanted or m.split(":")[0] == wanted for m in listed):
        return True, f"{wanted} at {local_url()}"
    return False, f"Server is up, but the model `{wanted}` is not installed (found: {', '.join(listed[:5]) or 'none'})."


def brains() -> list[dict]:
    """The reasoning engines the agent can run on, with availability."""
    local_ok, local_detail = local_llm_status()
    return [
        {"id": "offline", "label": "Rule-based agent", "available": True,
         "detail": "Forward-chaining diagnosis + search-based repair. Works offline, no key needed."},
        {"id": "claude", "label": f"Claude ({claude_model()})", "available": claude_configured(),
         "detail": ("Tool-using LLM agent via the Anthropic API." if claude_configured() else
                    "Set ANTHROPIC_API_KEY in backend/.env to enable.")},
        {"id": "local", "label": f"Local LLM ({local_model()})", "available": local_ok,
         "detail": local_detail},
    ]


def resolve_brain(requested: str) -> str:
    """Map 'auto' (or an unavailable choice) to a brain that can actually run."""
    requested = (requested or "auto").lower()
    if requested == "auto":
        requested = preferred_brain()
    if requested == "claude" and claude_configured():
        return "claude"
    if requested == "local" and local_llm_status()[0]:
        return "local"
    if requested == "auto" and claude_configured():
        return "claude"
    return "offline"
