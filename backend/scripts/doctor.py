"""Check local tracers using one tiny, self-contained example per language."""
import argparse

from app.execution.runners import available_languages
from app.execution.trace import trace_any


EXAMPLES = {
    "python": "x = 6\nprint(x * 7)\n",
    "javascript": "const x = 6;\nconsole.log(x * 7);\n",
    "c": '#include <stdio.h>\nint main(void) {\n int x = 6;\n printf("%d\\n", x * 7);\n return 0;\n}\n',
    "cpp": '#include <iostream>\nint main() {\n int x = 6;\n std::cout << x * 7 << "\\n";\n}\n',
    "java": ("public class Main {\n public static void main(String[] args) {\n"
             "  int x = 6;\n  System.out.println(x * 7);\n }\n}\n"),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--require-all", action="store_true", help="fail if any tools are missing")
    args = parser.parse_args()
    failed = False
    for language in available_languages():
        name = language["id"]
        label = language["label"].ljust(12)
        if not language["trace"]:
            print(label, "RUN ONLY" if language["available"] else "MISSING", language["hint"])
            failed |= args.require_all
            continue
        try:
            run = trace_any(name, EXAMPLES[name])
            if run and run["status"] == "ok" and run["steps"] and run["stdout"].strip() == "42":
                print(label, "PASS", len(run["steps"]), "steps, output 42")
                continue
            print(label, "FAIL", (run or {}).get("error") or "expected a trace with output 42")
        except (OSError, RuntimeError, ValueError) as exc:
            print(label, "FAIL", exc)
        failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
