"""Structured report over a code object tree, plus text rendering."""

from __future__ import annotations

import types
from collections import Counter
from dataclasses import dataclass

from .blocks import BasicBlock, Edge, control_flow_edges, split_blocks
from .expressions import Reconstruction, reconstruct
from .instructions import Instruction, decode
from .reader import nested_code_objects


@dataclass(frozen=True)
class CodeReport:
    name: str
    qualname: str
    filename: str
    first_line: int
    argcount: int
    posonlyargcount: int
    kwonlyargcount: int
    varnames: tuple[str, ...]
    names: tuple[str, ...]
    constants: tuple[str, ...]
    instructions: tuple[Instruction, ...]
    blocks: tuple[BasicBlock, ...]
    edges: tuple[Edge, ...]
    children: tuple["CodeReport", ...]
    expressions: Reconstruction

    @property
    def instruction_count(self) -> int:
        return len(self.instructions) + sum(child.instruction_count for child in self.children)

    def opcode_histogram(self) -> dict[str, int]:
        counter: Counter[str] = Counter()
        counter.update(instruction.opname for instruction in self.instructions)
        for child in self.children:
            counter.update(child.opcode_histogram())
        return dict(sorted(counter.items()))

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "qualname": self.qualname,
            "filename": self.filename,
            "first_line": self.first_line,
            "argcount": self.argcount,
            "posonlyargcount": self.posonlyargcount,
            "kwonlyargcount": self.kwonlyargcount,
            "varnames": list(self.varnames),
            "names": list(self.names),
            "constants": list(self.constants),
            "instructions": [instruction.to_dict() for instruction in self.instructions],
            "blocks": [
                {"start": block.start, "end": block.end, "size": len(block.instructions)}
                for block in self.blocks
            ],
            "edges": [edge.to_dict() for edge in self.edges],
            "expressions": self.expressions.to_dict(),
            "children": [child.to_dict() for child in self.children],
        }


def _constant_label(const: object) -> str:
    if isinstance(const, types.CodeType):
        return f"<code {const.co_qualname}>"
    return repr(const)


def analyze(code: types.CodeType) -> CodeReport:
    instructions = decode(code)
    blocks = split_blocks(instructions)
    return CodeReport(
        name=code.co_name,
        qualname=code.co_qualname,
        filename=code.co_filename,
        first_line=code.co_firstlineno,
        argcount=code.co_argcount,
        posonlyargcount=code.co_posonlyargcount,
        kwonlyargcount=code.co_kwonlyargcount,
        varnames=code.co_varnames,
        names=code.co_names,
        constants=tuple(_constant_label(const) for const in code.co_consts),
        instructions=tuple(instructions),
        blocks=tuple(blocks),
        edges=tuple(control_flow_edges(blocks)),
        children=tuple(analyze(child) for child in nested_code_objects(code)),
        expressions=reconstruct(code),
    )


def render_text(report: CodeReport, *, indent: int = 0) -> str:
    pad = "  " * indent
    lines = [
        f"{pad}code object {report.qualname} "
        f"(file {report.filename}, line {report.first_line}, "
        f"{len(report.instructions)} instructions, {len(report.blocks)} blocks)"
    ]
    for instruction in report.instructions:
        marker = ">>" if instruction.is_jump_target else "  "
        line_label = str(instruction.line) if instruction.line is not None else ""
        operand = f" {instruction.operand}" if instruction.operand else ""
        lines.append(
            f"{pad}{marker} {instruction.offset:>4}  {line_label:>4}  "
            f"{instruction.opname:<28}{operand}"
        )
    for child in report.children:
        lines.append("")
        lines.append(render_text(child, indent=indent + 1))
    return "\n".join(lines)


def render_source(report: CodeReport) -> str:
    """Reconstructed statements for a code object and its children.

    Nested code objects are shown under a comment header because
    their bodies are not yet spliced into the enclosing source;
    that is phase 4.
    """
    lines = [report.expressions.render()] if report.expressions.render() else []
    for child in report.children:
        lines.append(f"# code object {child.qualname}")
        body = render_source(child)
        if body:
            lines.append(body)
    return "\n".join(lines)
