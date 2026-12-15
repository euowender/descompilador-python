import ast
import unittest

from helpers import make_pyc  # noqa: F401  (puts src/ on sys.path)

from descompilador import compile_source, reconstruct
from descompilador.reader import load_pyc_bytes


def rendered(source: str) -> str:
    result = reconstruct(compile_source(source))
    assert result.complete, result.render()
    return result.render()


class RoundTripTests(unittest.TestCase):
    """Rendered definitions and comprehensions parse back to the same AST."""

    def assert_round_trip(self, source: str) -> None:
        self.assertEqual(
            ast.dump(ast.parse(source)),
            ast.dump(ast.parse(rendered(source))),
            rendered(source),
        )

    def test_function_signatures(self):
        for source in [
            "def f():\n    pass\n",
            "def f(a, b=2, c='x', d=None):\n    return a\n",
            "def f(a, /, b, *args, c, d=None, **kw):\n    return a\n",
            "def f(a: int, b: str = 'y', *args: float, c: bool, **kw: int) -> str:\n    return b\n",
            "def f(a=(1, 2), b=[1, 2]):\n    return a\n",
            "async def f(x):\n    return await g(x)\n",
            "def f():\n    yield 1\n    yield from xs\n",
        ]:
            with self.subTest(source=source):
                self.assert_round_trip(source)

    def test_decorators(self):
        for source in [
            "@dec\ndef f():\n    pass\n",
            "@dec\n@other(x)\ndef f():\n    pass\n",
            "@app.route('/x', methods=['GET'])\ndef view():\n    return 'ok'\n",
            "@dec\nclass C:\n    pass\n",
        ]:
            with self.subTest(source=source):
                self.assert_round_trip(source)

    def test_classes(self):
        for source in [
            "class C:\n    pass\n",
            "class C(Base, Other, metaclass=Meta):\n    x = 1\n",
            "class C:\n    x: int = 1\n    y: str\n    def m(self):\n        return self.x\n",
            "class Outer:\n    class Inner:\n        pass\n",
            "class C(Base):\n    def m(self):\n        return super().m()\n",
            "class C:\n    @staticmethod\n    def m(x):\n        return x\n    @property\n    def p(self):\n        return 1\n",
        ]:
            with self.subTest(source=source):
                self.assert_round_trip(source)

    def test_nested_functions_and_closures(self):
        for source in [
            "def outer():\n    n = 1\n    def inner():\n        nonlocal n\n        n += 1\n        return n\n    return inner\n",
            "def deco(fn):\n    def wrapper(*args, **kwargs):\n        return fn(*args, **kwargs)\n    return wrapper\n",
            "def f():\n    global g\n    g = 1\n    return g\n",
            "def f():\n    x = 1\n    class C:\n        y = x\n        def m(self):\n            return x\n    return C\n",
        ]:
            with self.subTest(source=source):
                self.assert_round_trip(source)

    def test_lambda(self):
        for source in [
            "f = lambda x, y=1: x + y\n",
            "f = (lambda x: x + 1)(2)\n",
            "handlers = [lambda x, i=i: x + i for i in range(3)]\n",
        ]:
            with self.subTest(source=source):
                self.assert_round_trip(source)

    def test_comprehensions(self):
        for source in [
            "ys = [x * 2 for x in xs]\n",
            "ys = [x for x in xs if x > 0]\n",
            "ys = [x * 2 for x in xs if x > 0 for y in x if y]\n",
            "d = {k: v for k, v in items if k}\n",
            "s = {x for x in xs}\n",
            "ys = [[y for y in x] for x in xs]\n",
            "d = {k: [y for y in k] for k in xs}\n",
            "ys = [x for x in xs if a or b]\n",
            "ys = [x for x in xs if not a]\n",
            "ys = [x if a else y for x in xs]\n",
            "ys = [y for x in xs if (y := f(x))]\n",
            "ys = [lambda: x for x in xs]\n",
            "class C:\n    ys = [x for x in xs]\n",
            "def f(xs):\n    ys = [x for x in xs if x]\n    return ys\n",
            "def f(xs):\n    return {k: v * 2 for k, v in xs}\n",
        ]:
            with self.subTest(source=source):
                self.assert_round_trip(source)

    def test_generator_expressions(self):
        for source in [
            "g = (x for x in xs)\n",
            "g = (x * 2 for x in xs if x > 0 for y in x if y)\n",
            "total = sum(x * y for x in xs for y in ys if x < y)\n",
        ]:
            with self.subTest(source=source):
                self.assert_round_trip(source)

    def test_module_with_definitions(self):
        self.assert_round_trip(
            "import os\n\ndef main():\n    print(os.getcwd())\n\nif __name__ == '__main__':\n    main()\n"
        )

    def test_docstrings(self):
        result = rendered('"""mod"""\ndef f():\n    """doc f"""\n    return 1\n')
        self.assertIn("'mod'", result)
        self.assertIn("'doc f'", result)


class NormalisationTests(unittest.TestCase):
    """Forms bytecode cannot distinguish are written in one equivalent form."""

    def test_and_condition_becomes_two_if_clauses(self):
        self.assertEqual(
            rendered("ys = [x for x in xs if a and b]\n"),
            "ys = [x for x in xs if a if b]",
        )

    def test_read_only_nonlocal_declaration_is_not_written(self):
        result = rendered(
            "def outer():\n    a = 1\n    def inner():\n        return a\n    return inner\n"
        )
        self.assertNotIn("nonlocal", result)


class BarrierTests(unittest.TestCase):
    def test_generic_type_parameters_are_a_barrier(self):
        result = reconstruct(compile_source("def f[T](x: T) -> T:\n    return x\n"))
        self.assertFalse(result.complete)
        self.assertIn("generic type parameters", result.unsupported[0].reason)

    def test_async_comprehension_is_a_barrier(self):
        result = reconstruct(
            compile_source("async def f():\n    return [x async for x in ait]\n")
        )
        self.assertFalse(result.complete)
        self.assertIn("async iteration", result.unsupported[0].reason)
        # The enclosing definition is still spliced, with a pass body.
        self.assertIn("async def f():", result.render())
        ast.parse(result.render())

    def test_compound_comprehension_condition_with_intermediate_jump(self):
        result = reconstruct(compile_source("ys = [x for x in xs if (a and b) or c]\n"))
        self.assertFalse(result.complete)
        self.assertIn("intermediate jump", result.unsupported[0].reason)


class SemanticTests(unittest.TestCase):
    def test_reconstructed_module_behaves_the_same(self):
        source = (
            "def classify(values):\n"
            "    return [v * 2 for v in values if v > 0]\n"
            "\n"
            "class Counter:\n"
            "    def __init__(self, start=0):\n"
            "        self.n = start\n"
            "    def bump(self):\n"
            "        self.n += 1\n"
            "        return self.n\n"
            "\n"
            "def make_adder(step):\n"
            "    def add(value):\n"
            "        return value + step\n"
            "    return add\n"
        )
        namespace = {}
        exec(rendered(source), namespace)
        self.assertEqual(namespace["classify"]([1, -2, 3]), [2, 6])
        counter = namespace["Counter"](10)
        self.assertEqual(counter.bump(), 11)
        self.assertEqual(namespace["make_adder"](5)(7), 12)

    def test_definitions_from_pyc_bytes(self):
        pyc = load_pyc_bytes(
            make_pyc("def double(values):\n    return [v * 2 for v in values]\n")
        )
        result = reconstruct(pyc.code)
        self.assertTrue(result.complete, result.render())
        self.assertIn("def double(values):", result.render())
        self.assertIn("[v * 2 for v in values]", result.render())


if __name__ == "__main__":
    unittest.main()
