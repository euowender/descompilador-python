import ast
import unittest

from helpers import make_pyc  # noqa: F401  (puts src/ on sys.path)

from descompilador import compile_source, reconstruct
from descompilador.reader import load_pyc_bytes


def statements(source: str) -> list[str]:
    result = reconstruct(compile_source(source))
    return [statement.text for statement in result.statements]


def function_body(source: str):
    code = compile_source(source)
    child = next(const for const in code.co_consts if hasattr(const, "co_name"))
    return reconstruct(child)


class ExpressionRoundTripTests(unittest.TestCase):
    """Rendered expressions must parse back to the same AST."""

    def assert_round_trip(self, expression: str) -> None:
        source = f"x = {expression}\n"
        result = reconstruct(compile_source(source))
        self.assertTrue(result.complete, result.render())
        rendered = result.statements[0].text
        self.assertEqual(
            ast.dump(ast.parse(source).body[0].value),
            ast.dump(ast.parse(rendered).body[0].value),
            rendered,
        )

    def test_arithmetic_precedence_and_associativity(self):
        for expression in [
            "(a + b) * c",
            "a + b * c",
            "a - b - c",
            "a - (b - c)",
            "a ** b ** c",
            "(a ** b) ** c",
            "-a ** 2",
            "(-a) ** 2",
            "2 ** -a",
            "~a + 1",
            "-(a + b)",
            "a | b & c ^ d",
            "a << 2 | b",
            "a * -b",
        ]:
            with self.subTest(expression=expression):
                self.assert_round_trip(expression)

    def test_boolean_and_comparison_expressions(self):
        for expression in [
            "not a and b",
            "not (a and b)",
            "a and b or c and d",
            "(a or b) and c",
            "a and (b or c)",
            "a < b <= c",
            "a == b != c",
            "a is not b",
            "a not in b",
            "not a == b",
        ]:
            with self.subTest(expression=expression):
                self.assert_round_trip(expression)

    def test_calls_attributes_and_subscripts(self):
        for expression in [
            "f(a, b=2)",
            "o.m(a)[0].n",
            "a[1:2]",
            "a[::2]",
            "a[:, 0]",
            "a[...]",
            "a.b.c",
        ]:
            with self.subTest(expression=expression):
                self.assert_round_trip(expression)

    def test_collections(self):
        for expression in [
            "[1, *b, 2]",
            "{1, 2}",
            "{*a, 1}",
            "{'a': 1, **d}",
            "{**a, 'k': 1, **b}",
            "(1, 2)",
            "(1,)",
            "(*a,)",
            "[]",
            "{}",
        ]:
            with self.subTest(expression=expression):
                self.assert_round_trip(expression)

    def test_fstrings(self):
        for expression in ["f'{a!r:>10}'", "f'a{b}c'", "f'{a:{w}}'", "f'{{literal}} {a}'"]:
            with self.subTest(expression=expression):
                self.assert_round_trip(expression)


class StatementTests(unittest.TestCase):
    def test_assignment_and_expression_statement(self):
        self.assertEqual(statements("x = a + 1\nprint(x)\n"), ["x = a + 1", "print(x)"])

    def test_augmented_assignment(self):
        self.assertEqual(statements("total += value\n"), ["total += value"])
        self.assertEqual(statements("obj.count -= 1\n"), ["obj.count -= 1"])

    def test_chained_assignment(self):
        self.assertEqual(statements("x = y = 1\n"), ["x = y = 1"])

    def test_tuple_swap_is_one_statement(self):
        self.assertEqual(statements("x, y = y, x\n"), ["x, y = y, x"])
        self.assertEqual(statements("x, y, z = z, y, x\n"), ["x, y, z = z, y, x"])

    def test_unpack_with_star(self):
        self.assertEqual(statements("head, *tail = seq\n"), ["head, *tail = seq"])
        self.assertEqual(statements("x, y = pair\n"), ["x, y = pair"])

    def test_attribute_and_subscript_stores(self):
        self.assertEqual(statements("a.b = 1\na[0] = 2\n"), ["a.b = 1", "a[0] = 2"])

    def test_annotated_assignment(self):
        self.assertEqual(statements("x: int = 1\n"), ["x: int = 1"])

    def test_delete_and_raise(self):
        self.assertEqual(statements("del x\n"), ["del x"])
        self.assertEqual(
            statements("raise ValueError('bad') from cause\n"),
            ["raise ValueError('bad') from cause"],
        )

    def test_imports(self):
        self.assertEqual(statements("import os.path\n"), ["import os.path"])
        self.assertEqual(statements("import os.path as p\n"), ["import os.path as p"])
        self.assertEqual(
            statements("from os import path as p, getcwd\n"),
            ["from os import path as p, getcwd"],
        )
        self.assertEqual(statements("from os import *\n"), ["from os import *"])

    def test_call_with_star_args_and_kwargs(self):
        self.assertEqual(
            statements("x = f(a, *args, **kw)\n"),
            ["x = f(a, *args, **kw)"],
        )

    def test_walrus_inside_call(self):
        self.assertEqual(statements("print(a := 5)\n"), ["print(a := 5)"])

    def test_return_inside_function(self):
        result = function_body("def f():\n    x = a + 1\n    return x * 2\n")
        self.assertTrue(result.complete, result.render())
        self.assertEqual(
            [statement.text for statement in result.statements],
            ["x = a + 1", "return x * 2"],
        )

    def test_await_and_yield_from(self):
        result = function_body("async def f():\n    x = await g()\n    return x\n")
        self.assertEqual(
            [statement.text for statement in result.statements],
            ["x = await g()", "return x"],
        )
        result = function_body("def f():\n    yield from g()\n    yield 1\n")
        self.assertEqual(
            [statement.text for statement in result.statements],
            ["yield from g()", "yield 1"],
        )

    def test_chained_comparison_continuation_is_not_duplicated(self):
        self.assertEqual(
            statements("x = a < b < c < d\ny = 1\n"),
            ["x = a < b < c < d", "y = 1"],
        )


class BarrierTests(unittest.TestCase):
    def test_control_flow_is_reconstructed(self):
        result = reconstruct(compile_source("x = 1\nif x:\n    y = 2\n"))
        self.assertTrue(result.complete, result.render())
        self.assertEqual(
            [s.text for s in result.statements],
            ["x = 1", "if x:\n    y = 2"],
        )

    def test_conditional_expression_is_reconstructed(self):
        result = reconstruct(compile_source("x = 1 if cond else 2\n"))
        self.assertTrue(result.complete, result.render())
        self.assertEqual(result.statements[0].text, "if cond:\n    x = 1\nelse:\n    x = 2")

    def test_function_body_is_a_placeholder_not_invented(self):
        result = reconstruct(compile_source("def f(a=1):\n    return a\n"))
        self.assertFalse(result.complete)
        self.assertEqual([s.text for s in result.statements], ["f = <function f>"])
        self.assertIn("phase 4", result.unsupported[0].reason)

    def test_reconstruction_from_pyc_bytes(self):
        pyc = load_pyc_bytes(make_pyc("total = price * quantity\n"))
        result = reconstruct(pyc.code)
        self.assertTrue(result.complete)
        self.assertEqual(result.statements[0].text, "total = price * quantity")

    def test_result_serializes_to_dict(self):
        payload = reconstruct(compile_source("x = a + b\n")).to_dict()
        self.assertTrue(payload["complete"])
        self.assertEqual(payload["statements"][0]["text"], "x = a + b")
        self.assertEqual(payload["unsupported"], [])


if __name__ == "__main__":
    unittest.main()
