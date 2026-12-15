import json
import unittest
from pathlib import Path

from helpers import *  # noqa: F401,F403  (puts src/ on sys.path)

from descompilador import analyze, compile_source, render_source

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"


def load_demo_data():
    text = (DOCS / "data.js").read_text(encoding="utf-8")
    prefix = "window.DEMO_DATA = "
    assert text.startswith(prefix)
    return json.loads(text[len(prefix):].rstrip().rstrip(";"))


class DemoDataTests(unittest.TestCase):
    def test_examples_match_real_decompiler_output(self):
        data = load_demo_data()
        self.assertGreaterEqual(len(data["examples"]), 5)
        for example in data["examples"]:
            report = analyze(
                compile_source(example["original"], filename=example["id"] + ".py")
            )
            self.assertEqual(
                render_source(report),
                example["reconstructed"],
                example["id"],
            )
            self.assertEqual(report.instruction_count, example["instructions"])

    def test_barrier_example_is_declared(self):
        data = load_demo_data()
        barrier = [item for item in data["examples"] if not item["complete"]]
        self.assertTrue(barrier, "demo must show a barrier, not only successes")
        self.assertTrue(all(item["barriers"] for item in barrier))

    def test_corpus_summary_is_consistent(self):
        corpus = load_demo_data()["corpus"]
        self.assertEqual(corpus["files"], 11)
        self.assertLessEqual(corpus["exactFiles"], corpus["parseableFiles"])
        self.assertLessEqual(corpus["parseableFiles"], corpus["files"])
        self.assertAlmostEqual(
            corpus["recovery"],
            corpus["recoveredStatements"] / corpus["originalStatements"],
            places=3,
        )

    def test_page_references_its_assets(self):
        index = (DOCS / "index.html").read_text(encoding="utf-8")
        for asset in ("style.css", "data.js", "app.js", "recovery-report.md"):
            self.assertIn(asset, index)
            self.assertTrue((DOCS / asset).is_file(), asset)


if __name__ == "__main__":
    unittest.main()
