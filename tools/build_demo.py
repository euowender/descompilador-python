"""Generate docs/data.js for the side-by-side view (phase 6).

Every example is compiled and decompiled here, at build time, by the
real decompiler in src/. The page therefore shows genuine output,
including the barrier example where recovery stops. Re-run after
changing the decompiler:

    PYTHONPATH=src python tools/build_demo.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from descompilador import analyze, compile_source, measure_source, render_source, render_text
from descompilador.metric import measure_stdlib_corpus

EXAMPLES = [
    {
        "id": "classify",
        "title": "Control flow",
        "note": "An elif comes back as a nested if: equivalent code, "
        "normalised form, and the strict metric says so.",
        "source": (
            "def classify(value):\n"
            "    if value > 0:\n"
            "        return 'positive'\n"
            "    elif value < 0:\n"
            "        return 'negative'\n"
            "    return 'zero'\n"
        ),
    },
    {
        "id": "inventory",
        "title": "Class and comprehension",
        "note": "Methods, defaults and a list comprehension spliced back "
        "into the class body.",
        "source": (
            "class Inventory:\n"
            "    def __init__(self):\n"
            "        self.items = {}\n"
            "\n"
            "    def add(self, name, amount=1):\n"
            "        self.items[name] = self.items.get(name, 0) + amount\n"
            "        return self.items[name]\n"
            "\n"
            "    def low_stock(self, limit=3):\n"
            "        return [name for name, qty in self.items.items() if qty < limit]\n"
        ),
    },
    {
        "id": "pipeline",
        "title": "Loop, try and dict comprehension",
        "note": "Exception handling inside a loop, recovered from the "
        "exception table.",
        "source": (
            "def summarise(rows):\n"
            "    totals = {}\n"
            "    for row in rows:\n"
            "        try:\n"
            "            amount = float(row['amount'])\n"
            "        except (KeyError, ValueError):\n"
            "            continue\n"
            "        totals[row['category']] = totals.get(row['category'], 0.0) + amount\n"
            "    return {name: round(value, 2) for name, value in totals.items() if value > 0}\n"
        ),
    },
    {
        "id": "decorator",
        "title": "Decorator and closure",
        "note": "A nested function, *args/**kwargs and an f-string, "
        "recovered exactly.",
        "source": (
            "def logged(fn):\n"
            "    def wrapper(*args, **kwargs):\n"
            "        print('calling', fn.__name__)\n"
            "        return fn(*args, **kwargs)\n"
            "    return wrapper\n"
            "\n"
            "\n"
            "@logged\n"
            "def greet(name, greeting='hello'):\n"
            "    return f'{greeting}, {name}'\n"
        ),
    },
    {
        "id": "barrier",
        "title": "Barrier: match patterns",
        "note": "What is not recovered is reported, never guessed. "
        "Match patterns stop reconstruction at a barrier.",
        "source": (
            "def describe(value):\n"
            "    match value:\n"
            "        case [first, *rest]:\n"
            "            return first\n"
            "        case {'name': name}:\n"
            "            return name\n"
            "        case _:\n"
            "            return None\n"
        ),
    },
]


def main() -> int:
    examples = []
    for example in EXAMPLES:
        source = example["source"]
        code = compile_source(source, filename=f"{example['id']}.py")
        report = analyze(code)
        metric = measure_source(source, name=example["id"])
        examples.append(
            {
                "id": example["id"],
                "title": example["title"],
                "note": example["note"],
                "original": source,
                "bytecode": render_text(report),
                "reconstructed": render_source(report),
                "instructions": report.instruction_count,
                "complete": metric.complete,
                "exact": metric.exact,
                "recovery": round(metric.recovery, 4),
                "barriers": list(metric.barriers),
            }
        )
    corpus = measure_stdlib_corpus()
    payload = {
        "examples": examples,
        "corpus": {
            "files": len(corpus.files),
            "exactFiles": corpus.exact_files,
            "parseableFiles": corpus.parseable_files,
            "completeFiles": corpus.complete_files,
            "recoveredStatements": corpus.recovered_statements,
            "originalStatements": corpus.original_statements,
            "recovery": round(corpus.recovery, 4),
        },
    }
    out = Path(__file__).resolve().parents[1] / "docs" / "data.js"
    out.write_text(
        "window.DEMO_DATA = " + json.dumps(payload, indent=2, ensure_ascii=False) + ";\n",
        encoding="utf-8",
    )
    print(f"wrote {out} with {len(examples)} examples")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
