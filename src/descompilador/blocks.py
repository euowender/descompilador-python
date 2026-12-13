"""Basic blocks and control-flow edges.

A basic block is a maximal straight-line run of instructions: control
enters at the first instruction and leaves after the last. Leaders are
the first instruction, every jump target and every instruction that
follows a jump or a return. Edges distinguish fallthrough from taken
jumps, which is exactly the distinction the control-flow reconstruction
phase will consume.
"""

from __future__ import annotations

from dataclasses import dataclass

from .instructions import Instruction


@dataclass(frozen=True)
class Edge:
    source: int  # block start offset
    target: int  # block start offset
    kind: str  # "fallthrough", "jump" or "conditional_jump"

    def to_dict(self) -> dict:
        return {"source": self.source, "target": self.target, "kind": self.kind}


@dataclass(frozen=True)
class BasicBlock:
    start: int
    instructions: tuple[Instruction, ...]

    @property
    def end(self) -> int:
        return self.instructions[-1].offset

    @property
    def last(self) -> Instruction:
        return self.instructions[-1]

    def to_dict(self) -> dict:
        return {
            "start": self.start,
            "end": self.end,
            "instructions": [instruction.to_dict() for instruction in self.instructions],
        }


def split_blocks(instructions: list[Instruction]) -> list[BasicBlock]:
    if not instructions:
        return []
    leaders = {instructions[0].offset}
    for index, instruction in enumerate(instructions):
        if instruction.jump_target is not None:
            leaders.add(instruction.jump_target)
        if instruction.is_jump_target:
            leaders.add(instruction.offset)
        if (instruction.is_conditional_jump or instruction.is_unconditional_jump or instruction.is_return) and index + 1 < len(instructions):
            leaders.add(instructions[index + 1].offset)

    blocks: list[BasicBlock] = []
    current: list[Instruction] = []
    for instruction in instructions:
        if instruction.offset in leaders and current:
            blocks.append(BasicBlock(start=current[0].offset, instructions=tuple(current)))
            current = []
        current.append(instruction)
    if current:
        blocks.append(BasicBlock(start=current[0].offset, instructions=tuple(current)))
    return blocks


def control_flow_edges(blocks: list[BasicBlock]) -> list[Edge]:
    starts = {block.start for block in blocks}
    edges: list[Edge] = []
    for index, block in enumerate(blocks):
        last = block.last
        next_start = blocks[index + 1].start if index + 1 < len(blocks) else None
        if last.is_unconditional_jump:
            if last.jump_target in starts:
                edges.append(Edge(block.start, last.jump_target, "jump"))
        elif last.is_conditional_jump:
            if last.jump_target in starts:
                edges.append(Edge(block.start, last.jump_target, "conditional_jump"))
            if next_start is not None:
                edges.append(Edge(block.start, next_start, "fallthrough"))
        elif last.is_return:
            continue
        elif next_start is not None:
            edges.append(Edge(block.start, next_start, "fallthrough"))
    return edges
