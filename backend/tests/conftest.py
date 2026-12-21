"""Shared test setup: every test gets its own empty metrics database."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config  # noqa: E402
from app.evaluation import store  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "metrics.db")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)   # learned cards of the real installation stay out of tests
