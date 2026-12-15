import ast
import unittest

from helpers import make_pyc  # noqa: F401  (puts src/ on sys.path)

from descompilador import compile_source, reconstruct
from descompilador.reader import load_pyc_bytes


def rendered(source: str) -> str:
    result = reconstruct(compile_source(source))
    assert result.complete, result.render()
    return result.render()


def function_body(source: str) -> str:
    code = compile_source(source)
    child = next(const for const in code.co_consts if hasattr(const, "co_name"))
    result = reconstruct(child)
    assert result.complete, result.render()
    return result.render()


class RoundTripTests(unittest.TestCase):
    """Rendered control flow must parse back to the same AST."""

    def assert_round_trip(self, source: str) -> None:
        self.assertEqual(
            ast.dump(ast.parse(source)),
            ast.dump(ast.parse(rendered(source))),
            rendered(source),
        )

    def assert_function_round_trip(self, source: str) -> None:
        expected = ast.parse(source).body[0].body
        got = ast.parse(function_body(source)).body
        self.assertEqual(
            [ast.dump(node) for node in expected],
            [ast.dump(node) for node in got],
            function_body(source),
        )

    def test_if_elif_else(self):
        self.assert_round_trip(
            "if x:\n    y = 1\nelif z:\n    y = 2\nelse:\n    y = 3\nprint(y)\n"
        )

    def test_if_without_else(self):
        self.assert_round_trip("if x:\n    y = 1\nz = 3\n")

    def test_compound_conditions(self):
        for source in [
            "if a and b:\n    y = 1\nelse:\n    y = 2\nz = 3\n",
            "if a or b:\n    y = 1\nelse:\n    y = 2\nz = 3\n",
            "if a and (b or c):\n    y = 1\nz = 3\n",
            "if not (a and b):\n    y = 1\nz = 3\n",
            "if not (a or b):\n    y = 1\nz = 3\n",
            "if not x:\n    y = 1\nelse:\n    y = 2\nz = 3\n",
            "if x is None:\n    y = 1\nz = 3\n",
            "if x is not None:\n    y = 1\nelse:\n    y = 2\nz = 3\n",
            "if a < b < c:\n    y = 1\nelse:\n    y = 2\nz = 3\n",
            "if (x := f()):\n    print(x)\nz = 3\n",
        ]:
            with self.subTest(source=source):
                self.assert_round_trip(source)

    def test_nested_if(self):
        self.assert_round_trip(
            "if x:\n    if y:\n        a()\n    else:\n        b()\nelse:\n    c()\nz = 3\n"
        )

    def test_while_loops(self):
        for source in [
            "while x:\n    x -= 1\nz = 3\n",
            "while a and b:\n    a -= 1\nz = 3\n",
            "while a or b:\n    a = b\nz = 3\n",
            "while not x:\n    x = 1\nz = 3\n",
            "while True:\n    a()\n    b()\n",
            "while (line := read()):\n    print(line)\nz = 3\n",
            "while x:\n    if x > 2:\n        break\n    x -= 1\nelse:\n    done()\nz = 3\n",
            "while x:\n    if x > 2:\n        continue\n    x -= 1\nz = 3\n",
        ]:
            with self.subTest(source=source):
                self.assert_round_trip(source)

    def test_for_loops(self):
        for source in [
            "for i in seq:\n    print(i)\nz = 3\n",
            "for a, b in seq:\n    print(a)\nz = 3\n",
            "for i in seq:\n    if i:\n        break\n    print(i)\nz = 3\n",
            "for i in seq:\n    if i:\n        continue\n    print(i)\nz = 3\n",
            "for i in seq:\n    if i:\n        break\nelse:\n    done()\nz = 3\n",
            "for i in seq:\n    for j in seq:\n        if j:\n            break\n    print(i)\nz = 3\n",
        ]:
            with self.subTest(source=source):
                self.assert_round_trip(source)

    def test_try_forms(self):
        for source in [
            "try:\n    f()\nexcept ValueError:\n    g()\nz = 3\n",
            "try:\n    f()\nexcept:\n    g()\nz = 3\n",
            "try:\n    f()\nexcept ValueError as e:\n    g(e)\nz = 3\n",
            "try:\n    f()\nexcept (KeyError, TypeError):\n    g()\nz = 3\n",
            "try:\n    f()\nexcept ValueError:\n    g()\nelse:\n    ok()\nz = 3\n",
            "try:\n    f()\nfinally:\n    g()\nz = 3\n",
            "try:\n    f()\nexcept ValueError:\n    g()\nfinally:\n    done()\nz = 3\n",
            "try:\n    try:\n        a()\n    except ValueError:\n        b()\nexcept TypeError:\n    c()\nz = 3\n",
            "try:\n    a()\nexcept ValueError:\n    raise\nz = 3\n",
        ]:
            with self.subTest(source=source):
                self.assert_round_trip(source)

    def test_with_forms(self):
        for source in [
            "with a() as x:\n    b(x)\nz = 3\n",
            "with a() as x, b() as y:\n    c(x, y)\nz = 3\n",
            "with a():\n    b()\nz = 3\n",
        ]:
            with self.subTest(source=source):
                self.assert_round_trip(source)

    def test_assert(self):
        self.assert_round_trip("assert x\nz = 3\n")
        self.assert_round_trip("assert x, msg()\nz = 3\n")

    def test_conditional_expression_with_merge_jump(self):
        self.assert_round_trip(
            "x = (alpha + beta + gamma + delta) if c else (epsilon + zeta + eta + theta)\n"
            "y = x * 2\nz = y + 1\nw = z + 1\n"
        )
        self.assert_round_trip("print(a if c else b)\nz = 3\n")

    def test_break_and_continue_inside_try_and_with(self):
        for source in [
            "for i in seq:\n    try:\n        a(i)\n    except ValueError:\n        break\n    print(i)\nz = 3\n",
            "for i in seq:\n    with open(i) as fh:\n        if fh:\n            break\n        print(fh)\nz = 3\n",
            "while x:\n    try:\n        a()\n    except ValueError:\n        break\n    x -= 1\nz = 3\n",
        ]:
            with self.subTest(source=source):
                self.assert_round_trip(source)

    def test_function_bodies(self):
        for source in [
            "def f(x):\n    if x:\n        return 1\n    return 0\n",
            "def f(seq):\n    total = 0\n    for i in seq:\n        total += i\n    return total\n",
            "def f():\n    try:\n        return g()\n    except ValueError:\n        return 0\n",
            "def f():\n    try:\n        return g()\n    finally:\n        b()\n",
            "def f(p):\n    with open(p) as fh:\n        return fh.read()\n",
            "def f(seq):\n    for i in seq:\n        try:\n            a(i)\n        except ValueError:\n            continue\n        print(i)\n    return 1\n",
        ]:
            with self.subTest(source=source):
                self.assert_function_round_trip(source)


class NormalizationTests(unittest.TestCase):
    """Equivalent forms the compiler makes indistinguishable."""

    def test_loop_else_without_break_becomes_continuation(self):
        self.assertEqual(
            rendered("for i in seq:\n    print(i)\nelse:\n    done()\nz = 3\n"),
            "for i in seq:\n    print(i)\ndone()\nz = 3",
        )

    def test_conditional_expression_with_duplicated_continuation(self):
        self.assertEqual(
            rendered("x = 1 if cond else 2\ny = 3\n"),
            "if cond:\n    x = 1\nelse:\n    x = 2\ny = 3",
        )

    def test_nested_with_merges_items(self):
        self.assertEqual(
            rendered("with a() as x:\n    with b() as y:\n        c(x, y)\nz = 3\n"),
            "with a() as x, b() as y:\n    c(x, y)\nz = 3",
        )


class BarrierTests(unittest.TestCase):
    def test_comprehension_is_reconstructed(self):
        result = reconstruct(compile_source("x = [i * 2 for i in seq]\nz = 3\n"))
        self.assertTrue(result.complete, result.render())
        self.assertEqual(result.statements[0].text, "x = [i * 2 for i in seq]")

    def test_async_for_is_a_barrier(self):
        code = compile_source("async def f(seq):\n    async for i in seq:\n        print(i)\n")
        child = next(const for const in code.co_consts if hasattr(const, "co_name"))
        result = reconstruct(child)
        self.assertFalse(result.complete)
        self.assertIn("async", result.unsupported[0].reason)

    def test_control_flow_from_pyc_bytes(self):
        pyc = load_pyc_bytes(
            make_pyc("total = 0\nfor value in values:\n    if value > 0:\n        total += value\nprint(total)\n")
        )
        result = reconstruct(pyc.code)
        self.assertTrue(result.complete, result.render())
        self.assertIn("for value in values:", result.render())
        self.assertIn("total += value", result.render())


class SemanticTests(unittest.TestCase):
    def test_reconstructed_function_behaves_the_same(self):
        source = (
            "def classify(values):\n"
            "    total = 0\n"
            "    for value in values:\n"
            "        if value < 0:\n"
            "            continue\n"
            "        if value == 0:\n"
            "            break\n"
            "        total += value\n"
            "    else:\n"
            "        total += 100\n"
            "    while total > 10:\n"
            "        total -= 3\n"
            "    try:\n"
            "        return total * 2\n"
            "    finally:\n"
            "        pass\n"
        )
        body = function_body(source)
        namespace = {}
        exec(f"def classify(values):\n" + "\n".join(f"    {line}" if line else line for line in body.split("\n")), namespace)
        original = {}
        exec(source, original)
        for values in [[1, 2, 3], [5, -1, 0, 9], [], [20, 20]]:
            self.assertEqual(namespace["classify"](values), original["classify"](values))


if __name__ == "__main__":
    unittest.main()
