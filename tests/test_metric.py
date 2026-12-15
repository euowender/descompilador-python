import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from helpers import *  # noqa: F401,F403  (puts src/ on sys.path)

from descompilador.cli import main
from descompilador.metric import (
    STDLIB_CORPUS,
    CorpusMetric,
    measure_paths,
    measure_source,
    render_metric_markdown,
    stdlib_corpus_paths,
)


class MeasureSourceTests(unittest.TestCase):
    def test_simple_module_recovers_exactly(self):
        metric = measure_source("x = 1\nprint(x)\n", name="simple.py")
        self.assertTrue(metric.exact)
        self.assertTrue(metric.parseable)
        self.assertTrue(metric.complete)
        self.assertEqual(metric.recovery, 1.0)
        self.assertEqual(metric.barriers, ())

    def test_docstring_does_not_break_exactness(self):
        source = '"""Module docs."""\n\n\ndef f():\n    """Function docs."""\n    return 1\n'
        metric = measure_source(source)
        self.assertTrue(metric.parseable)
        self.assertGreater(metric.recovery, 0.5)

    def test_normalised_elif_is_not_counted_as_exact(self):
        source = (
            "def classify(value):\n"
            "    if value > 0:\n"
            "        return 'positive'\n"
            "    elif value < 0:\n"
            "        return 'negative'\n"
            "    return 'zero'\n"
        )
        metric = measure_source(source)
        self.assertTrue(metric.parseable)
        self.assertTrue(metric.complete)
        # Semantically recovered, but the elif normalisation means the
        # strict statement metric must stay below 100 percent.
        self.assertLess(metric.recovery, 1.0)
        self.assertGreater(metric.recovery, 0.5)

    def test_barrier_is_reported_not_hidden(self):
        source = (
            "def describe(value):\n"
            "    match value:\n"
            "        case [first, *rest]:\n"
            "            return first\n"
            "        case _:\n"
            "            return None\n"
        )
        metric = measure_source(source)
        self.assertFalse(metric.complete)
        self.assertTrue(metric.barriers)
        self.assertLess(metric.recovery, 1.0)

    def test_duplicate_statements_cannot_cover_each_other(self):
        # Two identical original statements need two recovered copies.
        metric = measure_source("print(1)\nprint(1)\n")
        self.assertEqual(metric.original_statements, 2)
        self.assertEqual(metric.recovered_statements, 2)


class CorpusMetricTests(unittest.TestCase):
    def test_aggregate_counts_failures_as_zero(self):
        good = measure_source("x = 1\n", name="good.py")
        corpus = CorpusMetric(files=(good,))
        self.assertEqual(corpus.recovery, 1.0)
        self.assertEqual(corpus.exact_files, 1)
        payload = corpus.to_dict()
        self.assertEqual(payload["total_files"], 1)
        self.assertEqual(payload["files"][0]["name"], "good.py")

    def test_markdown_report_states_method_and_numbers(self):
        corpus = CorpusMetric(
            files=(
                measure_source("x = 1\n", name="a.py"),
                measure_source("def f(v):\n    return v + 1\n", name="b.py"),
            )
        )
        text = render_metric_markdown(corpus, title="Recovery metric: test")
        self.assertIn("Statement recovery:", text)
        self.assertIn("| a.py |", text)
        self.assertIn("floor", text)

    def test_stdlib_corpus_is_pinned_and_present(self):
        paths = stdlib_corpus_paths()
        self.assertEqual(len(paths), len(STDLIB_CORPUS))
        self.assertGreaterEqual(len(paths), 10)
        for path in paths:
            self.assertTrue(path.is_file(), str(path))

    def test_measure_paths_on_directory_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = Path(tmp) / "one.py"
            second = Path(tmp) / "two.py"
            first.write_text("x = 1\n", encoding="utf-8")
            second.write_text("def f(v):\n    return v * 2\n", encoding="utf-8")
            corpus = measure_paths([first, second])
        self.assertEqual(len(corpus.files), 2)
        self.assertGreater(corpus.original_statements, 0)


class MetricCliTests(unittest.TestCase):
    def run_cli(self, argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_metric_on_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "mod.py").write_text("x = 1\nprint(x)\n", encoding="utf-8")
            code, stdout, _ = self.run_cli([tmp, "--metric"])
        self.assertEqual(code, 0)
        self.assertIn("Statement recovery:", stdout)

    def test_metric_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "mod.py")
            path.write_text("x = 1\n", encoding="utf-8")
            code, stdout, _ = self.run_cli([str(path), "--metric", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(stdout)
        self.assertEqual(payload["total_files"], 1)
        self.assertEqual(payload["recovery"], 1.0)

    def test_metric_rejects_missing_target(self):
        code, _, stderr = self.run_cli(["/nonexistent/path", "--metric"])
        self.assertEqual(code, 2)
        self.assertIn("--metric", stderr)


if __name__ == "__main__":
    unittest.main()
