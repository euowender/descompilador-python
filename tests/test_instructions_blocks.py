import unittest

from helpers import make_pyc  # noqa: F401  (sets up sys.path)

from descompilador import analyze, categorize, compile_source, decode
from descompilador.blocks import control_flow_edges, split_blocks


def instructions_of(source: str):
    return decode(compile_source(source))


class DecodeTests(unittest.TestCase):
    def test_offsets_increase_and_lines_are_tracked(self):
        instructions = instructions_of("x = 1\ny = x + 2\n")
        offsets = [instruction.offset for instruction in instructions]
        self.assertEqual(offsets, sorted(offsets))
        self.assertEqual(len(offsets), len(set(offsets)))
        lines = {instruction.line for instruction in instructions if instruction.line}
        self.assertTrue({1, 2}.issubset(lines))

    def test_constant_and_name_operands_are_resolved(self):
        instructions = instructions_of("total = 42\n")
        load_const = next(i for i in instructions if i.opname == "LOAD_CONST")
        store = next(i for i in instructions if i.category == "store")
        self.assertEqual(load_const.operand, "42")
        self.assertEqual(store.operand, "total")

    def test_local_operands_are_resolved_inside_functions(self):
        code = compile_source("def add(a, b):\n    return a + b\n")
        function = next(c for c in code.co_consts if hasattr(c, "co_name") and c.co_name == "add")
        operands = [i.operand for i in decode(function) if i.opname == "LOAD_FAST"]
        self.assertEqual(operands, ["a", "b"])

    def test_compare_operand_is_the_operator(self):
        instructions = instructions_of("ok = 1 < 2\n")
        compare = next(i for i in instructions if i.opname == "COMPARE_OP")
        self.assertEqual(compare.operand, "<")
        self.assertEqual(compare.category, "compare")

    def test_conditional_jump_target_points_at_a_real_instruction(self):
        instructions = instructions_of("x = 1\nif x:\n    y = 2\nelse:\n    y = 3\n")
        jump = next(i for i in instructions if i.is_conditional_jump)
        self.assertIsNotNone(jump.jump_target)
        self.assertIn(jump.jump_target, {i.offset for i in instructions})
        target = next(i for i in instructions if i.offset == jump.jump_target)
        self.assertTrue(target.is_jump_target)

    def test_stack_effect_is_reported_for_simple_opcodes(self):
        instructions = instructions_of("x = 1\n")
        load_const = next(i for i in instructions if i.opname == "LOAD_CONST")
        self.assertEqual(load_const.stack_effect, 1)

    def test_categories(self):
        self.assertEqual(categorize("POP_JUMP_IF_FALSE"), "conditional_jump")
        self.assertEqual(categorize("JUMP_FORWARD"), "jump")
        self.assertEqual(categorize("RETURN_VALUE"), "return")
        self.assertEqual(categorize("CALL"), "call")
        self.assertEqual(categorize("LOAD_GLOBAL"), "load")
        self.assertEqual(categorize("STORE_FAST"), "store")
        self.assertEqual(categorize("BINARY_OP"), "binary")


class BlockTests(unittest.TestCase):
    SOURCE = "x = 1\nif x > 0:\n    y = 2\nelse:\n    y = 3\nprint(y)\n"

    def test_if_else_splits_into_blocks(self):
        blocks = split_blocks(instructions_of(self.SOURCE))
        self.assertGreaterEqual(len(blocks), 4)
        starts = [block.start for block in blocks]
        self.assertEqual(starts, sorted(starts))
        covered = [i.offset for block in blocks for i in block.instructions]
        self.assertEqual(covered, [i.offset for i in instructions_of(self.SOURCE)])

    def test_edges_distinguish_jump_from_fallthrough(self):
        blocks = split_blocks(instructions_of(self.SOURCE))
        edges = control_flow_edges(blocks)
        kinds = {edge.kind for edge in edges}
        self.assertIn("conditional_jump", kinds)
        self.assertIn("fallthrough", kinds)
        starts = {block.start for block in blocks}
        for edge in edges:
            self.assertIn(edge.source, starts)
            self.assertIn(edge.target, starts)

    def test_straight_line_code_is_one_block_without_jump_edges(self):
        blocks = split_blocks(instructions_of("x = 1\ny = 2\n"))
        self.assertEqual(len(blocks), 1)
        self.assertEqual(control_flow_edges(blocks), [])

    def test_loop_has_a_backward_edge(self):
        source = "total = 0\nfor value in [1, 2]:\n    total += value\n"
        blocks = split_blocks(instructions_of(source))
        edges = control_flow_edges(blocks)
        self.assertTrue(any(edge.target < edge.source for edge in edges))


class ReportTests(unittest.TestCase):
    def test_report_recurses_into_functions_and_classes(self):
        source = (
            "class Greeter:\n"
            "    def greet(self, name):\n"
            "        return 'hello ' + name\n"
        )
        report = analyze(compile_source(source))
        child_names = [child.name for child in report.children]
        self.assertEqual(child_names, ["Greeter"])
        method_names = [child.name for child in report.children[0].children]
        self.assertEqual(method_names, ["greet"])
        self.assertGreater(report.instruction_count, len(report.instructions))
        self.assertIn("LOAD_CONST", report.opcode_histogram())

    def test_report_dict_round_trips_through_json(self):
        import json

        report = analyze(compile_source("def f(x):\n    return x * 2\n"))
        payload = json.loads(json.dumps(report.to_dict()))
        self.assertEqual(payload["children"][0]["name"], "f")
        self.assertTrue(payload["instructions"])


if __name__ == "__main__":
    unittest.main()
