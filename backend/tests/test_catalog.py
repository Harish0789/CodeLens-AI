import json

from app.data.samples import BUGS
from app.execution.trace import quick_run
from app.main import examples
from scripts.export_examples import TARGET


def test_bundled_examples_match_api():
    menu = examples()
    assert json.loads(TARGET.read_text(encoding="utf-8")) == menu
    ids = {item["id"] for item in menu}
    assert len(ids) == len(menu)
    assert {"running_total", "two_problems", "factorial_loop"} <= ids
    assert all(item["code"] and item["title"] and item["group"] for item in menu)


def test_logic_exercises_still_match_reference_solutions():
    for bug in BUGS:
        if bug.get("give_expected"):
            result = quick_run(bug["fixed"], bug.get("stdin", ""))
            assert result["status"] == "ok"
            assert bug["expected_output"] == result["stdout"], bug["id"]
