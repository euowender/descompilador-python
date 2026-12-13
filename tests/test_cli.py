import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from helpers import make_pyc

from descompilador.cli import main


class CliTests(unittest.TestCase):
    def run_cli(self, argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def write(self, tmp: str, name: str, data) -> str:
        path = Path(tmp) / name
        if isinstance(data, bytes):
            path.write_bytes(data)
        else:
            path.write_text(data, encoding="utf-8")
        return str(path)

    def test_disassemble_pyc_as_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, "sample.pyc", make_pyc("x = 1\nprint(x)\n"))
            code, out, _ = self.run_cli([path])
        self.assertEqual(code, 0)
        self.assertIn("LOAD_CONST", out)
        self.assertIn("timestamp-based", out)

    def test_disassemble_pyc_as_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, "sample.pyc", make_pyc("def f():\n    return 1\n"))
            code, out, _ = self.run_cli([path, "--json"])
        payload = json.loads(out)
        self.assertEqual(code, 0)
        self.assertFalse(payload["header"]["hash_based"])
        self.assertEqual(payload["code"]["children"][0]["name"], "f")
        self.assertGreater(payload["instruction_count"], 0)

    def test_source_reconstruction(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, "sample.py", "total = price * quantity\nprint(total)\n")
            code, out, _ = self.run_cli([path, "--source"])
        self.assertEqual(code, 0)
        self.assertIn("total = price * quantity", out)
        self.assertIn("print(total)", out)

    def test_json_includes_expressions(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, "sample.pyc", make_pyc("x = a + b\n"))
            code, out, _ = self.run_cli([path, "--json"])
        payload = json.loads(out)
        self.assertEqual(code, 0)
        expressions = payload["code"]["expressions"]
        self.assertTrue(expressions["complete"])
        self.assertEqual(expressions["statements"][0]["text"], "x = a + b")

    def test_header_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, "sample.pyc", make_pyc("x = 1\n", flags=0b01))
            code, out, _ = self.run_cli([path, "--header"])
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["hash_based"])

    def test_python_source_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, "sample.py", "value = base + 4\n")
            code, out, _ = self.run_cli([path])
        self.assertEqual(code, 0)
        self.assertIn("BINARY_OP", out)

    def test_missing_file_returns_2(self):
        code, _, err = self.run_cli(["/nonexistent/sample.pyc"])
        self.assertEqual(code, 2)
        self.assertIn("not found", err)

    def test_foreign_magic_returns_1_with_clear_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, "old.pyc", b"\x00\x00\x00\x00" + make_pyc("x = 1\n")[4:])
            code, _, err = self.run_cli([path])
        self.assertEqual(code, 1)
        self.assertIn("unsupported .pyc magic", err)

    def test_header_flag_rejected_for_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, "sample.py", "x = 1\n")
            code, _, err = self.run_cli([path, "--header"])
        self.assertEqual(code, 2)
        self.assertIn("--header", err)


if __name__ == "__main__":
    unittest.main()
