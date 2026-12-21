"""Source Code Analyzer: issues, complexity and structure."""
import pytest

from app.analyzer.static import analyze


def codes(source: str) -> set[str]:
    return {issue["code"] for issue in analyze(source)["issues"]}


@pytest.mark.parametrize("source, expected", [
    ("x = 10\nfor i in range(3):\n    x = x + i\nprint(x)\n", "O(1)"),
    ("n = int(input())\nfor i in range(n):\n    print(i)\n", "O(n)"),
    ("n = 5\nfor i in range(n):\n    for j in range(n):\n        print(i * j)\n", "O(n\u00b2)"),
    ("def bs(a, x):\n    lo, hi = 0, len(a) - 1\n    while lo <= hi:\n        mid = (lo + hi) // 2\n"
     "        if a[mid] < x:\n            lo = mid + 1\n        else:\n            hi = mid - 1\n    return lo\n"
     "print(bs([1, 2, 3], 2))\n", "O(log n)"),
    ("def fib(n):\n    if n <= 1:\n        return n\n    return fib(n - 1) + fib(n - 2)\nprint(fib(6))\n", "O(2\u207f)"),
    ("xs = [3, 1, 2]\nxs.sort()\nprint(xs)\n", "O(n log n)"),
])
def test_time_complexity_estimates(source, expected):
    assert analyze(source)["complexity"]["time"] == expected


def test_space_complexity_sees_growing_collections_and_recursion():
    assert analyze("n = int(input())\nsq = [i * i for i in range(n)]\nprint(sq)\n")["complexity"]["space"] == "O(n)"
    assert analyze("def f(n):\n    if n == 0:\n        return 0\n    return n + f(n - 1)\nprint(f(4))\n")["complexity"]["space"] == "O(n)"
    assert analyze("x = 1\nprint(x)\n")["complexity"]["space"] == "O(1)"


def test_problems_are_found_before_running():
    assert "off-by-one" in codes("a = [1, 2]\nfor i in range(len(a) + 1):\n    print(a[i])\n")
    assert "loop-no-progress" in codes("i = 0\nwhile i < 5:\n    print(i)\n")
    assert "undefined-name" in codes("total = 0\nprint(totl)\n")
    assert "undefined-name" in codes("for n in [1, 2]:\n    total += n\nprint(total)\n")
    assert "division-by-zero" in codes("print(10 / 0)\n")
    assert "input-is-string" in codes("age = input()\nif age > 18:\n    print('adult')\n")
    assert "str-plus-number" in codes("print('Age: ' + 5)\n")
    assert "no-base-case" in codes("def f(n):\n    return n * f(n - 1)\nprint(f(3))\n")
    assert "unbound-local" in codes("count = 0\ndef bump():\n    count += 1\nbump()\n")
    assert "arg-count" in codes("def area(w, h):\n    return w * h\nprint(area(5))\n")
    assert "unreachable-code" in codes("def f():\n    return 1\n    print('never')\nprint(f())\n")
    assert "always-true-condition" in codes("x = 3\nif x == 1 or 2:\n    print('yes')\n")


def test_clean_code_has_no_findings():
    result = analyze("def add(a, b):\n    return a + b\n\nprint(add(2, 3))\n")
    assert result["issues"] == []
    assert result["quality"]["label"] == "Excellent"


def test_syntax_error_gets_a_plain_language_hint():
    result = analyze("for i in range(3)\n    print(i)\n")
    assert not result["ok"]
    assert result["syntax_error"]["kind"] == "missing-colon"
    assert "colon" in result["syntax_error"]["hint"]
    assert result["ast"] is None and result["tokens"]["total"] > 0


def test_structure_tokens_ast_and_flowchart_are_reported():
    result = analyze("def fact(n):\n    if n <= 1:\n        return 1\n    return n * fact(n - 1)\n\nprint(fact(5))\n")
    assert result["structure"]["functions"][0]["recursive"] is True
    assert result["tokens"]["counts"]["keyword"] >= 3
    assert result["ast"]["label"] == "Module"
    assert result["flow"]["mermaid"].startswith("flowchart TD")
    assert "n2{" in result["flow"]["mermaid"]  # the `if` on line 2 is a decision node
