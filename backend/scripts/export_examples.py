"""Refresh the editor's built-in example list from the Python source of truth."""
import json
from pathlib import Path

from app.data.samples import example_menu

TARGET = Path(__file__).resolve().parents[2] / "frontend" / "src" / "examples.json"

if __name__ == "__main__":
    TARGET.write_text(json.dumps(example_menu(), ensure_ascii=False, indent=2) + "\n",
                      encoding="utf-8", newline="\n")
