"""Instruction decoding: operands resolved against the code object.

``dis`` supplies the raw instruction stream (including the adaptive
cache entries of Python 3.11+, which it already skips). This layer
adds what the later decompilation phases need and ``dis`` does not
model as data: a stable instruction record, the operand resolved
against constants/names/locals, jump targets as offsets, a coarse
category per opcode and the net stack effect.
"""

from __future__ import annotations

import dis
import types
from dataclasses import dataclass

_CONDITIONAL_JUMPS = {
    "POP_JUMP_IF_FALSE",
    "POP_JUMP_IF_TRUE",
    "POP_JUMP_IF_NONE",
    "POP_JUMP_IF_NOT_NONE",
    "JUMP_IF_FALSE_OR_POP",
    "JUMP_IF_TRUE_OR_POP",
    "FOR_ITER",
}
_UNCONDITIONAL_JUMPS = {"JUMP_FORWARD", "JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT"}
_RETURNS = {"RETURN_VALUE", "RETURN_CONST"}
_CALLS = {"CALL", "CALL_FUNCTION_EX", "CALL_KW"}


def categorize(opname: str) -> str:
    if opname in _CONDITIONAL_JUMPS:
        return "conditional_jump"
    if opname in _UNCONDITIONAL_JUMPS:
        return "jump"
    if opname in _RETURNS:
        return "return"
    if opname in _CALLS:
        return "call"
    if opname.startswith("LOAD_"):
        return "load"
    if opname.startswith("STORE_") or opname.startswith("DELETE_"):
        return "store"
    if opname.startswith("BINARY_") or opname.startswith("INPLACE_"):
        return "binary"
    if opname == "COMPARE_OP":
        return "compare"
    if opname.startswith("MAKE_") or opname.startswith("BUILD_"):
        return "build"
    return "other"


@dataclass(frozen=True)
class Instruction:
    offset: int
    opname: str
    opcode: int
    arg: int | None
    operand: str
    category: str
    line: int | None
    is_jump_target: bool
    jump_target: int | None
    stack_effect: int | None

    @property
    def is_conditional_jump(self) -> bool:
        return self.category == "conditional_jump"

    @property
    def is_unconditional_jump(self) -> bool:
        return self.category == "jump"

    @property
    def is_return(self) -> bool:
        return self.category == "return"

    def to_dict(self) -> dict:
        return {
            "offset": self.offset,
            "opname": self.opname,
            "arg": self.arg,
            "operand": self.operand,
            "category": self.category,
            "line": self.line,
            "is_jump_target": self.is_jump_target,
            "jump_target": self.jump_target,
            "stack_effect": self.stack_effect,
        }


def _localsplus_names(code: types.CodeType) -> tuple[str, ...]:
    names = getattr(code, "co_localsplusnames", None)
    if names:
        return tuple(names)
    return code.co_varnames + code.co_cellvars + code.co_freevars


def resolve_operand(code: types.CodeType, opname: str, opcode: int, arg: int | None, fallback: str) -> str:
    """Human-readable operand, resolved from the code object tables."""
    if arg is None:
        return ""
    if opcode in dis.hasconst:
        if 0 <= arg < len(code.co_consts):
            const = code.co_consts[arg]
            if isinstance(const, types.CodeType):
                return f"<code {const.co_qualname}>"
            return repr(const)
        return fallback
    if opcode in dis.hasname:
        if 0 <= arg < len(code.co_names):
            return code.co_names[arg]
        return fallback
    if opcode in dis.haslocal:
        names = _localsplus_names(code)
        if 0 <= arg < len(names):
            return names[arg]
        return fallback
    if opcode in dis.hasfree:
        names = code.co_cellvars + code.co_freevars
        if 0 <= arg < len(names):
            return names[arg]
        return fallback
    if opcode in dis.hascompare:
        index = arg >> 4
        if 0 <= index < len(dis.cmp_op):
            return dis.cmp_op[index]
        return fallback
    return fallback


def decode(code: types.CodeType) -> list[Instruction]:
    """Decode every instruction of one code object, in offset order."""
    instructions: list[Instruction] = []
    for raw in dis.get_instructions(code):
        category = categorize(raw.opname)
        jump_target = None
        if category in ("jump", "conditional_jump") and isinstance(raw.argval, int):
            jump_target = raw.argval
        try:
            effect = dis.stack_effect(raw.opcode, raw.arg)
        except (ValueError, IndexError):
            effect = None
        instructions.append(
            Instruction(
                offset=raw.offset,
                opname=raw.opname,
                opcode=raw.opcode,
                arg=raw.arg,
                operand=resolve_operand(code, raw.opname, raw.opcode, raw.arg, raw.argrepr),
                category=category,
                line=raw.starts_line,
                is_jump_target=bool(raw.is_jump_target),
                jump_target=jump_target,
                stack_effect=effect,
            )
        )
    return instructions
