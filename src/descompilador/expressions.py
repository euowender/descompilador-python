"""Expression reconstruction from the operand stack (phase 2).

The simulator walks one code object in offset order, maintaining a
stack of expression trees instead of values. Loads push leaves,
operators pop their operands and push a combined tree, and stores
turn the top of the stack into a statement. Rendering walks the tree
with Python's operator precedence, so parentheses appear exactly
where removing them would change the meaning.

Short-circuit operators are the one place where expression bytecode
contains jumps: ``and``/``or`` and chained comparisons are recognised
by their compiler patterns (``COPY`` + conditional jump, and
``SWAP``/``COPY``/``COMPARE_OP`` respectively) and reconstructed as
single expressions. Every other jump is control flow, which is
phase 3: reconstruction stops at that instruction, keeps the
statements recovered so far and reports the barrier instead of
guessing. Function and class bodies are phase 4 and appear as
explicit placeholders, never as invented source.
"""

from __future__ import annotations

import dis
import types
from dataclasses import dataclass, field

# Precedence levels, low to high, following the Python grammar.
_PREC_YIELD = 1
_PREC_WALRUS = 2
_PREC_OR = 3
_PREC_AND = 4
_PREC_NOT = 5
_PREC_COMPARE = 6
_PREC_BIT_OR = 7
_PREC_BIT_XOR = 8
_PREC_BIT_AND = 9
_PREC_SHIFT = 10
_PREC_ADD = 11
_PREC_MUL = 12
_PREC_UNARY = 13
_PREC_POWER = 14
_PREC_AWAIT = 15
_PREC_POSTFIX = 16
_PREC_ATOM = 17

_BINARY_PRECEDENCE = {
    "|": _PREC_BIT_OR,
    "^": _PREC_BIT_XOR,
    "&": _PREC_BIT_AND,
    "<<": _PREC_SHIFT,
    ">>": _PREC_SHIFT,
    "+": _PREC_ADD,
    "-": _PREC_ADD,
    "*": _PREC_MUL,
    "@": _PREC_MUL,
    "/": _PREC_MUL,
    "//": _PREC_MUL,
    "%": _PREC_MUL,
    "**": _PREC_POWER,
}

# Opcodes that only set up or tear down a frame; they carry no source.
_NOISE = {"RESUME", "NOP", "CACHE", "MAKE_CELL", "COPY_FREE_VARS", "SETUP_ANNOTATIONS"}

_STORE_OPS = {"STORE_NAME", "STORE_FAST", "STORE_GLOBAL", "STORE_DEREF", "STORE_ATTR", "STORE_SUBSCR"}


@dataclass(frozen=True)
class Expr:
    """One reconstructed expression tree.

    ``kind`` selects the node type, ``value`` holds the operator,
    name or constant, ``children`` the operand subtrees and ``extra``
    kind-specific payloads (call keywords, dict items, unpack data).
    """

    kind: str
    value: object = None
    children: tuple["Expr", ...] = ()
    extra: object = None

    @property
    def precedence(self) -> int:
        if self.kind == "binop":
            return _BINARY_PRECEDENCE[self.value]
        if self.kind == "boolop":
            return _PREC_AND if self.value == "and" else _PREC_OR
        if self.kind in ("compare",):
            return _PREC_COMPARE
        if self.kind == "unary":
            return _PREC_NOT if self.value == "not" else _PREC_UNARY
        if self.kind == "walrus":
            return _PREC_WALRUS
        if self.kind in ("yield", "yield_from"):
            return _PREC_YIELD
        if self.kind == "await":
            return _PREC_AWAIT
        if self.kind in ("call", "attr", "subscript"):
            return _PREC_POSTFIX
        return _PREC_ATOM

    def render(self, parent_precedence: int = 0, *, strict: bool = False) -> str:
        """Render with parentheses only where precedence requires them.

        ``strict`` parenthesises at equal precedence too, which is how
        the right operand of a left-associative operator and the left
        operand of ``**`` are rendered.
        """
        text = self._render_bare()
        if self.precedence < parent_precedence or (strict and self.precedence == parent_precedence):
            return f"({text})"
        return text

    def _render_bare(self) -> str:
        kind = self.kind
        if kind == "const":
            return _render_const(self.value)
        if kind == "name":
            return str(self.value)
        if kind == "null":
            return "<null>"
        if kind == "code":
            return f"<code {self.value}>"
        if kind == "function":
            return f"<function {self.value}>"
        if kind == "binop":
            left, right = self.children
            if self.value == "**":
                # Right-associative, and binds tighter than a unary
                # operator on its left: -a ** 2 is -(a ** 2).
                return f"{left.render(_PREC_POWER, strict=True)} ** {right.render(_PREC_UNARY)}"
            prec = self.precedence
            return f"{left.render(prec)} {self.value} {right.render(prec, strict=True)}"
        if kind == "unary":
            operand = self.children[0]
            if self.value == "not":
                return f"not {operand.render(_PREC_NOT)}"
            inner = operand.render(_PREC_UNARY)
            if operand.kind == "unary" and operand.value == self.value:
                inner = f"({operand._render_bare()})"
            return f"{self.value}{inner}"
        if kind == "boolop":
            prec = self.precedence
            return f" {self.value} ".join(child.render(prec, strict=True) for child in self.children)
        if kind == "compare":
            parts = [self.children[0].render(_PREC_COMPARE, strict=True)]
            for operator, operand in zip(self.value, self.children[1:]):
                parts.append(operator)
                parts.append(operand.render(_PREC_COMPARE, strict=True))
            return " ".join(parts)
        if kind == "call":
            function, args = self.children[0], self.children[1:]
            rendered = [arg.render() for arg in args]
            for keyword, value in self.extra or ():
                rendered.append(f"**{value.render()}" if keyword is None else f"{keyword}={value.render()}")
            return f"{function.render(_PREC_POSTFIX)}({', '.join(rendered)})"
        if kind == "attr":
            return f"{self.children[0].render(_PREC_POSTFIX)}.{self.value}"
        if kind == "subscript":
            obj, index = self.children
            if index.kind == "tuple":
                inner = ", ".join(element.render() for element in index.children)
            else:
                inner = index.render()
            return f"{obj.render(_PREC_POSTFIX)}[{inner}]"
        if kind == "slice":
            lower, upper, step = self.children
            text = f"{_slice_part(lower)}:{_slice_part(upper)}"
            if step is not None and not (step.kind == "const" and step.value is None):
                text += f":{_slice_part(step)}"
            return text
        if kind == "tuple":
            if not self.children:
                return "()"
            inner = ", ".join(child.render() for child in self.children)
            if len(self.children) == 1:
                inner += ","
            return f"({inner})"
        if kind == "list":
            return f"[{', '.join(child.render() for child in self.children)}]"
        if kind == "set":
            return "{" + ", ".join(child.render() for child in self.children) + "}"
        if kind == "dict":
            parts = []
            for key, value in self.extra:
                parts.append(f"**{value.render()}" if key is None else f"{key.render()}: {value.render()}")
            return "{" + ", ".join(parts) + "}"
        if kind == "starred":
            return f"*{self.children[0].render(_PREC_POSTFIX)}"
        if kind == "walrus":
            return f"{self.value} := {self.children[0].render()}"
        if kind == "await":
            return f"await {self.children[0].render(_PREC_AWAIT)}"
        if kind == "yield":
            return "yield" if not self.children else f"yield {self.children[0].render()}"
        if kind == "yield_from":
            return f"yield from {self.children[0].render()}"
        if kind == "fstring":
            return _render_fstring(self)
        if kind == "formatted":
            # A lone FORMAT_VALUE is a whole f-string; inside
            # BUILD_STRING the parts are rendered by _fstring_inner.
            return _render_fstring(Expr("fstring", children=(self,)))
        if kind == "import_module":
            return f"<module {self.value[0]}>"
        if kind == "unpack_item":
            return f"<unpack {self.extra[1]}>"
        return f"<{kind}>"


def _render_const(value: object) -> str:
    if value is Ellipsis:
        return "..."
    if isinstance(value, tuple):
        inner = ", ".join(_render_const(item) for item in value)
        if len(value) == 1:
            inner += ","
        return f"({inner})"
    if isinstance(value, frozenset):
        if not value:
            return "frozenset()"
        return "{" + ", ".join(_render_const(item) for item in value) + "}"
    return repr(value)


def _slice_part(expr: Expr | None) -> str:
    if expr is None or (expr.kind == "const" and expr.value is None):
        return ""
    return expr.render()


def _render_formatted(expr: Expr) -> str:
    """The inside of one f-string replacement field, without braces."""
    value, conversion, spec = expr.children[0], expr.value, expr.extra
    text = value.render()
    if conversion:
        text += f"!{conversion}"
    if spec is not None:
        text += ":" + _format_spec_text(spec)
    return text


def _format_spec_text(spec: Expr) -> str:
    if spec.kind == "const" and isinstance(spec.value, str):
        return spec.value.replace("{", "{{").replace("}", "}}")
    if spec.kind == "fstring":
        return _fstring_inner(spec)
    if spec.kind == "formatted":
        # Newer 3.12 patch releases pass the nested field directly
        # instead of wrapping it in BUILD_STRING with an empty part.
        return "{" + _render_formatted(spec) + "}"
    return "{" + spec.render() + "}"


def _fstring_inner(expr: Expr) -> str:
    parts = []
    for part in expr.children:
        if part.kind == "const" and isinstance(part.value, str):
            parts.append(
                part.value.replace("\\", "\\\\")
                .replace("{", "{{")
                .replace("}", "}}")
                .replace("\n", "\\n")
                .replace("\r", "\\r")
                .replace("\t", "\\t")
            )
        elif part.kind == "formatted":
            parts.append("{" + _render_formatted(part) + "}")
        else:
            parts.append("{" + part.render() + "}")
    return "".join(parts)


def _render_fstring(expr: Expr) -> str:
    inner = _fstring_inner(expr)
    quote = "'" if '"' in inner and "'" not in inner else '"'
    return f"f{quote}{inner.replace(quote, chr(92) + quote)}{quote}"


@dataclass(frozen=True)
class Statement:
    kind: str
    text: str
    line: int | None
    offset: int

    def to_dict(self) -> dict:
        return {"kind": self.kind, "text": self.text, "line": self.line, "offset": self.offset}


@dataclass(frozen=True)
class Unsupported:
    offset: int
    opname: str
    reason: str

    def to_dict(self) -> dict:
        return {"offset": self.offset, "opname": self.opname, "reason": self.reason}


@dataclass(frozen=True)
class Reconstruction:
    """Statements recovered from one code object.

    ``complete`` is false when a barrier stopped reconstruction or a
    placeholder stands in for a body a later phase will recover.
    """

    statements: tuple[Statement, ...]
    unsupported: tuple[Unsupported, ...]
    complete: bool
    residual: tuple[str, ...] = ()

    def render(self) -> str:
        lines = [statement.text for statement in self.statements]
        for item in self.unsupported:
            lines.append(f"# unsupported: {item.opname} at offset {item.offset}: {item.reason}")
        return "\n".join(lines)

    def to_dict(self) -> dict:
        return {
            "complete": self.complete,
            "statements": [statement.to_dict() for statement in self.statements],
            "unsupported": [item.to_dict() for item in self.unsupported],
            "residual_stack": list(self.residual),
        }


_NULL = Expr("null")


@dataclass
class _PendingAssignment:
    targets: list[str]
    expr: Expr
    line: int | None
    offset: int
    augmented: str | None = None


@dataclass
class _Simulator:
    code: types.CodeType
    instructions: list
    index: int = 0
    stack: list[Expr] = field(default_factory=list)
    statements: list[Statement] = field(default_factory=list)
    unsupported: list[Unsupported] = field(default_factory=list)
    stopped: bool = False
    skip_from: int | None = None
    pending: _PendingAssignment | None = None
    unpack_groups: dict[int, dict] = field(default_factory=dict)
    next_unpack_group: int = 0
    import_pending: dict | None = None
    keyword_names: tuple[str, ...] | None = None
    limits: list[int] = field(default_factory=list)

    # -- helpers -----------------------------------------------------

    @property
    def current(self):
        return self.instructions[self.index] if self.index < len(self.instructions) else None

    def peek(self, ahead: int = 0):
        pos = self.index + ahead
        return self.instructions[pos] if pos < len(self.instructions) else None

    def pop(self) -> Expr:
        if not self.stack:
            raise _Barrier(self.current, "operand stack underflow")
        return self.stack.pop()

    def pop_many(self, count: int) -> list[Expr]:
        if len(self.stack) < count:
            raise _Barrier(self.current, "operand stack underflow")
        items = self.stack[len(self.stack) - count :] if count else []
        del self.stack[len(self.stack) - count :]
        return list(items)

    def emit(self, kind: str, text: str, instruction) -> None:
        self.flush_pending()
        self.statements.append(
            Statement(kind, text, instruction.starts_line if instruction else None, instruction.offset if instruction else 0)
        )

    def flush_pending(self) -> None:
        if self.pending is None:
            return
        pending, self.pending = self.pending, None
        if pending.augmented:
            text = f"{pending.targets[0]} {pending.augmented} {pending.expr.children[1].render()}"
            kind = "augmented_assignment"
        else:
            text = f"{' = '.join(pending.targets)} = {pending.expr.render()}"
            kind = "assignment"
        self.statements.append(Statement(kind, text, pending.line, pending.offset))

    def barrier(self, instruction, reason: str) -> None:
        self.flush_pending()
        self.unsupported.append(Unsupported(instruction.offset, instruction.opname, reason))
        self.stopped = True

    # -- main loop ---------------------------------------------------

    def run(self) -> Reconstruction:
        try:
            self.process_until(None)
        except _Barrier as exc:
            if exc.instruction is not None and not self.stopped:
                self.barrier(exc.instruction, exc.reason)
        self.flush_pending()
        residual = tuple(expr.render() for expr in self.stack if expr.kind != "null")
        return Reconstruction(
            statements=tuple(self.statements),
            unsupported=tuple(self.unsupported),
            complete=not self.unsupported and not residual,
            residual=residual,
        )

    def process_until(self, target_offset: int | None) -> None:
        if target_offset is not None:
            self.limits.append(target_offset)
        try:
            while not self.stopped:
                instruction = self.current
                if instruction is None:
                    return
                if target_offset is not None and instruction.offset >= target_offset:
                    return
                if self.skip_from is not None and instruction.offset >= self.skip_from:
                    # The compiler duplicates the continuation after a
                    # chained comparison (and after await/yield-from
                    # cleanup); it was already reconstructed once.
                    self.index = len(self.instructions)
                    return
                self.step()
        finally:
            if target_offset is not None:
                self.limits.pop()

    def step(self) -> None:
        instruction = self.current
        opname = instruction.opname
        handler = _HANDLERS.get(opname)
        if handler is None:
            self.index += 1
            self.barrier(instruction, "control flow and statement forms land in phase 3")
            return
        handler(self, instruction)


class _Barrier(Exception):
    def __init__(self, instruction, reason: str) -> None:
        self.instruction = instruction
        self.reason = reason
        super().__init__(reason)


# -- instruction handlers ---------------------------------------------
# Each handler consumes its instruction (advancing ``index``) and
# updates the simulated stack. Pattern handlers consume several.


def _skip(sim: _Simulator, instruction) -> None:
    sim.index += 1


def _push_null(sim: _Simulator, instruction) -> None:
    sim.stack.append(_NULL)
    sim.index += 1


def _load_const(sim: _Simulator, instruction) -> None:
    value = instruction.argval
    if isinstance(value, types.CodeType):
        sim.stack.append(Expr("code", value.co_qualname, extra=value))
    else:
        sim.stack.append(Expr("const", value))
    sim.index += 1


def _load_name(sim: _Simulator, instruction) -> None:
    if instruction.opname in ("LOAD_GLOBAL", "LOAD_ATTR") and instruction.arg & 1:
        sim.stack.append(_NULL)
    if instruction.opname == "LOAD_ATTR":
        obj = sim.pop() if not (instruction.arg & 1) else sim.stack.pop(-2)
        # With the null bit set the stack is [..., null, obj]; the
        # attribute replaces obj, leaving [..., null, attr] for CALL.
        sim.stack.append(Expr("attr", instruction.argval, (obj,)))
    elif instruction.opname == "LOAD_ASSERTION_ERROR":
        sim.stack.append(Expr("name", "AssertionError"))
    elif instruction.opname == "LOAD_BUILD_CLASS":
        sim.stack.append(Expr("name", "__build_class__"))
    else:
        sim.stack.append(Expr("name", instruction.argval))
    sim.index += 1


# BINARY_OP operand order in CPython 3.12 (dis._nb_ops).
_BINARY_OPERATORS = (
    "+", "&", "//", "<<", "@", "*", "%", "|", "**", ">>", "-", "/", "^",
    "+=", "&=", "//=", "<<=", "@=", "*=", "%=", "|=", "**=", ">>=", "-=", "/=", "^=",
)


def _binary(sim: _Simulator, instruction) -> None:
    if not 0 <= instruction.arg < len(_BINARY_OPERATORS):
        raise _Barrier(instruction, "unknown BINARY_OP operand")
    operator = _BINARY_OPERATORS[instruction.arg]
    right, left = sim.pop(), sim.pop()
    augmented = operator if operator.endswith("=") else None
    base = operator[:-1] if augmented else operator
    sim.stack.append(Expr("binop", base, (left, right), extra=augmented))
    sim.index += 1


def _unary(sim: _Simulator, instruction) -> None:
    operator = {"UNARY_NEGATIVE": "-", "UNARY_INVERT": "~", "UNARY_NOT": "not"}[instruction.opname]
    sim.stack.append(Expr("unary", operator, (sim.pop(),)))
    sim.index += 1


def _compare(sim: _Simulator, instruction) -> None:
    if instruction.opname == "COMPARE_OP":
        operator = instruction.argval
    elif instruction.opname == "IS_OP":
        operator = "is not" if instruction.arg else "is"
    else:
        operator = "not in" if instruction.arg else "in"
    right, left = sim.pop(), sim.pop()
    sim.stack.append(Expr("compare", (operator,), (left, right)))
    sim.index += 1


def _copy(sim: _Simulator, instruction) -> None:
    following = sim.peek(1)
    after = sim.peek(2)
    if (
        instruction.arg == 1
        and following is not None
        and following.opname in ("POP_JUMP_IF_FALSE", "POP_JUMP_IF_TRUE")
        and after is not None
        and after.opname == "POP_TOP"
        and sim.stack
    ):
        _boolop(sim, instruction, following)
        return
    if not 1 <= instruction.arg <= len(sim.stack):
        raise _Barrier(instruction, "COPY outside the operand stack")
    sim.stack.append(sim.stack[-instruction.arg])
    sim.index += 1


def _boolop(sim: _Simulator, instruction, jump) -> None:
    """COPY 1; POP_JUMP_IF_FALSE/TRUE L; POP_TOP; <right>; L:  is and/or."""
    left = sim.stack[-1]
    operator = "and" if jump.opname == "POP_JUMP_IF_FALSE" else "or"
    target = jump.argval
    sim.index += 3
    sim.process_until(target)
    if sim.stopped:
        return
    if len(sim.stack) < 2 or sim.stack[-2] is not left:
        raise _Barrier(instruction, "short-circuit pattern left an unexpected stack")
    right = sim.stack.pop()
    sim.stack.pop()
    operands: list[Expr] = []
    for side in (left, right):
        if side.kind == "boolop" and side.value == operator:
            operands.extend(side.children)
        else:
            operands.append(side)
    sim.stack.append(Expr("boolop", operator, tuple(operands)))


def _swap(sim: _Simulator, instruction) -> None:
    first, second = sim.peek(1), sim.peek(2)
    if (
        instruction.arg == 2
        and first is not None
        and first.opname == "COPY"
        and first.arg == 2
        and second is not None
        and second.opname == "COMPARE_OP"
        and len(sim.stack) >= 2
    ):
        _chained_compare(sim, instruction)
        return
    following = [sim.peek(ahead) for ahead in range(1, instruction.arg + 1)]
    if (
        instruction.arg >= 2
        and len(sim.stack) >= instruction.arg
        and all(item is not None and item.opname in ("STORE_NAME", "STORE_FAST", "STORE_GLOBAL", "STORE_DEREF") for item in following)
    ):
        # Tuple assignment without a tuple object: the values are
        # already on the stack in target order, SWAP only reverses
        # them for the stores. Reconstruct the single statement so
        # the simultaneous assignment (a swap) is not lost.
        values = sim.stack[len(sim.stack) - instruction.arg :]
        del sim.stack[len(sim.stack) - instruction.arg :]
        targets = ", ".join(str(item.argval) for item in following)
        rendered = ", ".join(value.render() for value in values)
        sim.index += 1 + instruction.arg
        sim.emit("tuple_assignment", f"{targets} = {rendered}", instruction)
        return
    if not 2 <= instruction.arg <= len(sim.stack):
        raise _Barrier(instruction, "SWAP outside the operand stack")
    sim.stack[-1], sim.stack[-instruction.arg] = sim.stack[-instruction.arg], sim.stack[-1]
    sim.index += 1


def _chained_compare(sim: _Simulator, instruction) -> None:
    """SWAP 2; COPY 2; COMPARE_OP; COPY 1; POP_JUMP_IF_FALSE L; POP_TOP ...

    The middle operand stays on the stack for the next comparison.
    The block at L duplicates the continuation with the false result,
    so reconstruction stops when it reaches L: the continuation was
    already recovered on the fallthrough path.
    """
    base = len(sim.stack) - 2
    left, middle = sim.stack[-2], sim.stack[-1]
    operands = [left, middle]
    operators: list[str] = []
    sim.stack[-2:] = [middle]
    while True:
        if len(sim.stack) == base + 2:
            sim.stack[-2:] = [sim.stack[-1]]
        compare = sim.peek(2)
        copy = sim.peek(3)
        jump = sim.peek(4)
        pop = sim.peek(5)
        if (
            compare is None
            or copy is None
            or copy.opname != "COPY"
            or copy.arg != 1
            or jump is None
            or jump.opname != "POP_JUMP_IF_FALSE"
            or pop is None
            or pop.opname != "POP_TOP"
        ):
            raise _Barrier(instruction, "chained comparison in a jump context lands in phase 3")
        operators.append(compare.argval)
        cleanup = jump.argval
        sim.skip_from = cleanup if sim.skip_from is None else min(sim.skip_from, cleanup)
        sim.index += 6
        # Evaluate the next operand until the stack holds exactly
        # [middle, next] and a comparison (final or chained) follows.
        while not sim.stopped:
            following = sim.current
            if following is None:
                raise _Barrier(instruction, "chained comparison runs past the code object")
            if len(sim.stack) == base + 2 and following.opname == "COMPARE_OP":
                operators.append(following.argval)
                operands.append(sim.stack[-1])
                sim.index += 1
                del sim.stack[base:]
                sim.stack.append(Expr("compare", tuple(operators), tuple(operands)))
                return
            if (
                len(sim.stack) == base + 2
                and following.opname == "SWAP"
                and following.arg == 2
                and sim.peek(1) is not None
                and sim.peek(1).opname == "COPY"
                and sim.peek(1).arg == 2
                and sim.peek(2) is not None
                and sim.peek(2).opname == "COMPARE_OP"
            ):
                operands.append(sim.stack[-1])
                break
            sim.step()
        if sim.stopped:
            return


def _pop_top(sim: _Simulator, instruction) -> None:
    expr = sim.pop()
    sim.index += 1
    if expr.kind == "null":
        return
    if expr.kind == "import_module":
        _flush_import(sim, instruction)
        return
    if sim.pending is not None and sim.pending.expr is expr:
        sim.flush_pending()
        return
    if expr.kind == "unpack_item":
        return
    sim.emit("expression", expr.render(), instruction)


def _store(sim: _Simulator, instruction) -> None:
    opname = instruction.opname
    if opname == "STORE_ATTR":
        obj = sim.pop()
        expr = sim.pop()
        target = f"{obj.render(_PREC_POSTFIX)}.{instruction.argval}"
    elif opname == "STORE_SUBSCR":
        index = sim.pop()
        obj = sim.pop()
        expr = sim.pop()
        if obj.kind == "name" and obj.value == "__annotations__" and index.kind == "const" and isinstance(index.value, str):
            sim.index += 1
            if sim.pending is not None and sim.pending.targets == [index.value] and not sim.pending.augmented:
                pending, sim.pending = sim.pending, None
                sim.statements.append(
                    Statement(
                        "annotated_assignment",
                        f"{index.value}: {expr.render()} = {pending.expr.render()}",
                        pending.line,
                        pending.offset,
                    )
                )
            else:
                sim.emit("annotation", f"{index.value}: {expr.render()}", instruction)
            return
        target = f"{obj.render(_PREC_POSTFIX)}[{index.render()}]"
    else:
        expr = sim.pop()
        target = str(instruction.argval)
    sim.index += 1
    _assign(sim, instruction, target, expr)


def _assign(sim: _Simulator, instruction, target: str, expr: Expr) -> None:
    if expr.kind == "unpack_item":
        group_id, position, starred, source = expr.extra
        group = sim.unpack_groups[group_id]
        group["targets"][position] = f"*{target}" if starred else target
        if all(item is not None for item in group["targets"]):
            del sim.unpack_groups[group_id]
            targets = ", ".join(group["targets"])
            sim.emit("unpack_assignment", f"{targets} = {source.render()}", instruction)
        return
    if expr.kind in ("import_module", "import_from"):
        _import_store(sim, instruction, target, expr)
        return
    # Walrus: the same tree is still on the stack below the copy that
    # was just stored, and the next instruction consumes it as a value
    # rather than storing it again (which would be a chained target).
    following = sim.current
    limit = sim.limits[-1] if sim.limits else None
    if (
        any(item is expr for item in sim.stack)
        and following is not None
        and following.opname not in _STORE_OPS
        and (limit is None or following.offset < limit)
    ):
        sim.flush_pending()
        for pos in range(len(sim.stack) - 1, -1, -1):
            if sim.stack[pos] is expr:
                sim.stack[pos] = Expr("walrus", target, (expr,))
                break
        return
    if sim.pending is not None and sim.pending.expr is expr and not sim.pending.augmented:
        sim.pending.targets.append(target)
        return
    sim.flush_pending()
    augmented = None
    if expr.kind == "binop" and expr.extra and expr.children[0].render() == target:
        augmented = expr.extra
    sim.pending = _PendingAssignment([target], expr, instruction.starts_line, instruction.offset, augmented)


def _delete(sim: _Simulator, instruction) -> None:
    if instruction.opname == "DELETE_ATTR":
        target = f"{sim.pop().render(_PREC_POSTFIX)}.{instruction.argval}"
    elif instruction.opname == "DELETE_SUBSCR":
        index, obj = sim.pop(), sim.pop()
        target = f"{obj.render(_PREC_POSTFIX)}[{index.render()}]"
    else:
        target = str(instruction.argval)
    sim.index += 1
    sim.emit("delete", f"del {target}", instruction)


def _return(sim: _Simulator, instruction) -> None:
    if instruction.opname == "RETURN_CONST":
        value = instruction.argval
        expr = Expr("code", value.co_qualname, extra=value) if isinstance(value, types.CodeType) else Expr("const", value)
    else:
        expr = sim.pop()
    sim.index += 1
    trailing_none = expr.kind == "const" and expr.value is None and sim.current is None or (
        expr.kind == "const"
        and expr.value is None
        and sim.skip_from is not None
        and sim.current is not None
        and sim.current.offset >= sim.skip_from
    )
    if trailing_none:
        # An implicit return and an explicit ``return None`` compile
        # identically; the trailing one is not written back.
        sim.flush_pending()
        return
    sim.emit("return", f"return {expr.render()}", instruction)


def _raise(sim: _Simulator, instruction) -> None:
    if instruction.arg == 0:
        text = "raise"
    elif instruction.arg == 1:
        text = f"raise {sim.pop().render()}"
    elif instruction.arg == 2:
        cause, exception = sim.pop(), sim.pop()
        text = f"raise {exception.render()} from {cause.render()}"
    else:
        raise _Barrier(instruction, "unknown RAISE_VARARGS form")
    sim.index += 1
    sim.emit("raise", text, instruction)


def _build_collection(sim: _Simulator, instruction) -> None:
    kind = {"BUILD_LIST": "list", "BUILD_TUPLE": "tuple", "BUILD_SET": "set"}[instruction.opname]
    elements = sim.pop_many(instruction.arg)
    sim.stack.append(Expr(kind, children=tuple(elements)))
    sim.index += 1


def _build_map(sim: _Simulator, instruction) -> None:
    if instruction.opname == "BUILD_CONST_KEY_MAP":
        keys = sim.pop()
        values = sim.pop_many(instruction.arg)
        if keys.kind != "const" or not isinstance(keys.value, tuple):
            raise _Barrier(instruction, "BUILD_CONST_KEY_MAP without a constant key tuple")
        items = tuple((Expr("const", key), value) for key, value in zip(keys.value, values))
    else:
        flat = sim.pop_many(2 * instruction.arg)
        items = tuple((flat[pos], flat[pos + 1]) for pos in range(0, len(flat), 2))
    sim.stack.append(Expr("dict", extra=items))
    sim.index += 1


def _extend_collection(sim: _Simulator, instruction) -> None:
    if instruction.arg != 1:
        raise _Barrier(instruction, "collection building inside a comprehension lands in phase 4")
    item = sim.pop()
    if not sim.stack:
        raise _Barrier(instruction, "operand stack underflow")
    collection = sim.stack[-1]
    if instruction.opname in ("LIST_EXTEND", "SET_UPDATE"):
        if collection.kind not in ("list", "set"):
            raise _Barrier(instruction, "extend target is not a literal being built")
        if item.kind in ("list", "tuple", "set"):
            elements = item.children
        else:
            elements = (Expr("starred", children=(item,)),)
        sim.stack[-1] = Expr(collection.kind, children=collection.children + elements)
    else:  # DICT_UPDATE / DICT_MERGE
        if collection.kind != "dict":
            raise _Barrier(instruction, "dict update target is not a literal being built")
        items = item.extra if item.kind == "dict" else ((None, item),)
        sim.stack[-1] = Expr("dict", extra=collection.extra + items)
    sim.index += 1


def _append_collection(sim: _Simulator, instruction) -> None:
    if instruction.opname == "MAP_ADD":
        if instruction.arg != 1:
            raise _Barrier(instruction, "dict comprehension lands in phase 4")
        value, key = sim.pop(), sim.pop()
        collection = sim.stack[-1] if sim.stack else None
        if collection is None or collection.kind != "dict":
            raise _Barrier(instruction, "MAP_ADD target is not a literal being built")
        sim.stack[-1] = Expr("dict", extra=collection.extra + ((key, value),))
    else:
        if instruction.arg != 1:
            raise _Barrier(instruction, "comprehension element building lands in phase 4")
        item = sim.pop()
        collection = sim.stack[-1] if sim.stack else None
        expected = "list" if instruction.opname == "LIST_APPEND" else "set"
        if collection is None or collection.kind != expected:
            raise _Barrier(instruction, "append target is not a literal being built")
        sim.stack[-1] = Expr(expected, children=collection.children + (item,))
    sim.index += 1


def _subscript(sim: _Simulator, instruction) -> None:
    if instruction.opname == "BINARY_SLICE":
        upper, lower, obj = sim.pop(), sim.pop(), sim.pop()
        index = Expr("slice", children=(lower, upper, None))
    else:
        index, obj = sim.pop(), sim.pop()
    sim.stack.append(Expr("subscript", children=(obj, index)))
    sim.index += 1


def _build_slice(sim: _Simulator, instruction) -> None:
    parts = sim.pop_many(instruction.arg)
    while len(parts) < 3:
        parts.append(None)
    sim.stack.append(Expr("slice", children=tuple(parts)))
    sim.index += 1


def _keyword_names(sim: _Simulator, instruction) -> None:
    sim.keyword_names = tuple(instruction.argval)
    sim.index += 1


def _call(sim: _Simulator, instruction) -> None:
    args = sim.pop_many(instruction.arg)
    function = sim.pop()
    if sim.stack and sim.stack[-1].kind in ("null", "name", "attr") or sim.stack:
        # The slot below the callable is the NULL pushed by
        # PUSH_NULL/LOAD_GLOBAL/LOAD_ATTR, or the self of an unbound
        # method; either way the rendered call is the same.
        if sim.stack:
            sim.stack.pop()
    keywords: tuple = ()
    if sim.keyword_names:
        names = sim.keyword_names
        sim.keyword_names = None
        if len(names) > len(args):
            raise _Barrier(instruction, "KW_NAMES longer than the argument list")
        keywords = tuple(zip(names, args[len(args) - len(names) :]))
        args = args[: len(args) - len(names)]
    sim.stack.append(Expr("call", children=(function, *args), extra=keywords))
    sim.index += 1


def _call_function_ex(sim: _Simulator, instruction) -> None:
    keywords: list = []
    if instruction.arg & 1:
        mapping = sim.pop()
        if mapping.kind == "dict":
            for key, value in mapping.extra:
                if key is None:
                    keywords.append((None, value))
                elif key.kind == "const" and isinstance(key.value, str):
                    keywords.append((key.value, value))
                else:
                    raise _Barrier(instruction, "call keyword mapping with a non-string key")
        else:
            keywords.append((None, mapping))
    arguments = sim.pop()
    function = sim.pop()
    if sim.stack:
        sim.stack.pop()  # NULL / self slot, as in CALL
    if arguments.kind in ("list", "tuple"):
        args = list(arguments.children)
    else:
        args = [Expr("starred", children=(arguments,))]
    sim.stack.append(Expr("call", children=(function, *args), extra=tuple(keywords)))
    sim.index += 1


def _intrinsic_1(sim: _Simulator, instruction) -> None:
    if instruction.arg == 5:  # INTRINSIC_UNARY_POSITIVE
        sim.stack.append(Expr("unary", "+", (sim.pop(),)))
    elif instruction.arg == 6:  # INTRINSIC_LIST_TO_TUPLE
        value = sim.pop()
        if value.kind == "list":
            value = Expr("tuple", children=value.children)
        sim.stack.append(value)
    elif instruction.arg == 2:  # INTRINSIC_IMPORT_STAR
        module = sim.stack[-1] if sim.stack else _NULL
        sim.index += 1
        name = module.value[0] if module.kind == "import_module" else module.render()
        sim.emit("import", f"from {name} import *", instruction)
        return
    else:
        raise _Barrier(instruction, f"intrinsic {instruction.argval} is not reconstructed yet")
    sim.index += 1


def _make_function(sim: _Simulator, instruction) -> None:
    code_expr = sim.pop()
    if code_expr.kind != "code":
        raise _Barrier(instruction, "MAKE_FUNCTION without a code constant")
    flags = instruction.arg
    # Pushed in order defaults, kwdefaults, annotations, closure;
    # popped in reverse. The values belong to the function header,
    # which phase 4 reconstructs with the body.
    for flag in (8, 4, 2, 1):
        if flags & flag:
            sim.pop()
    sim.stack.append(Expr("function", code_expr.value))
    sim.unsupported.append(
        Unsupported(instruction.offset, instruction.opname, f"body of {code_expr.value} lands in phase 4")
    )
    sim.index += 1


def _load_closure(sim: _Simulator, instruction) -> None:
    sim.stack.append(Expr("name", instruction.argval))
    sim.index += 1


def _unpack(sim: _Simulator, instruction) -> None:
    source = sim.pop()
    if instruction.opname == "UNPACK_SEQUENCE":
        count, starred_at = instruction.arg, None
    else:  # UNPACK_EX: low byte before the star, high byte after
        before, after = instruction.arg & 0xFF, instruction.arg >> 8
        count, starred_at = before + after + 1, before
    group_id = sim.next_unpack_group
    sim.next_unpack_group += 1
    sim.unpack_groups[group_id] = {"targets": [None] * count}
    # The first target is on top of the stack, so placeholders are
    # pushed in reverse target order.
    for position in reversed(range(count)):
        sim.stack.append(
            Expr("unpack_item", extra=(group_id, position, position == starred_at, source))
        )
    sim.index += 1


def _import_name(sim: _Simulator, instruction) -> None:
    fromlist = sim.pop()
    level = sim.pop()
    names = fromlist.value if fromlist.kind == "const" and isinstance(fromlist.value, tuple) else ()
    level_value = level.value if level.kind == "const" and isinstance(level.value, int) else 0
    sim.stack.append(Expr("import_module", (instruction.argval, level_value, names)))
    sim.index += 1


def _import_from(sim: _Simulator, instruction) -> None:
    if not sim.stack or sim.stack[-1].kind != "import_module":
        raise _Barrier(instruction, "IMPORT_FROM without an imported module")
    module = sim.stack[-1]
    sim.stack.append(Expr("import_from", instruction.argval, (module,)))
    sim.index += 1


def _import_store(sim: _Simulator, instruction, target: str, expr: Expr) -> None:
    if expr.kind == "import_module":
        module, level, _names = expr.value
        dots = "." * level
        if target == module.split(".")[0] and not level:
            text = f"import {module}"
        else:
            text = f"import {dots}{module} as {target}"
        sim.emit("import", text, instruction)
        return
    module, level, names = expr.children[0].value
    if not names:
        # IMPORT_FROM with an empty fromlist is ``import a.b as c``.
        sim.emit("import", f"import {'.' * level}{module} as {target}", instruction)
        return
    if sim.import_pending is None:
        sim.import_pending = {"module": "." * level + module, "names": [], "instruction": instruction}
    imported = expr.value
    sim.import_pending["names"].append(imported if imported == target else f"{imported} as {target}")


def _flush_import(sim: _Simulator, instruction) -> None:
    if sim.import_pending is None:
        return
    pending, sim.import_pending = sim.import_pending, None
    sim.emit("import", f"from {pending['module']} import {', '.join(pending['names'])}", pending["instruction"])


def _format_value(sim: _Simulator, instruction) -> None:
    spec = sim.pop() if instruction.arg & 0x04 else None
    value = sim.pop()
    conversion = {0: "", 1: "s", 2: "r", 3: "a"}[instruction.arg & 0x03]
    sim.stack.append(Expr("formatted", conversion, (value,), extra=spec))
    sim.index += 1


def _build_string(sim: _Simulator, instruction) -> None:
    parts = sim.pop_many(instruction.arg)
    sim.stack.append(Expr("fstring", children=tuple(parts)))
    sim.index += 1


def _yield(sim: _Simulator, instruction) -> None:
    value = sim.pop()
    if value.kind == "const" and value.value is None:
        sim.stack.append(Expr("yield"))
    else:
        sim.stack.append(Expr("yield", children=(value,)))
    sim.index += 1


def _await_or_yield_from(sim: _Simulator, instruction) -> None:
    """GET_AWAITABLE/GET_YIELD_FROM_ITER + SEND loop is await/yield-from.

    The compiler emits a send loop with a throw-cleanup block after
    the continuation; the cleanup is skipped like the chained
    comparison duplicate.
    """
    expected = ["LOAD_CONST", "SEND", "YIELD_VALUE", "RESUME"]
    for ahead, opname in enumerate(expected, start=1):
        following = sim.peek(ahead)
        if following is None or following.opname != opname:
            raise _Barrier(instruction, "await/yield-from send loop has an unexpected shape")
    cursor = sim.index + 5
    while cursor < len(sim.instructions) and sim.instructions[cursor].opname in (
        "JUMP_BACKWARD",
        "JUMP_BACKWARD_NO_INTERRUPT",
    ):
        cursor += 1
    if cursor >= len(sim.instructions) or sim.instructions[cursor].opname != "END_SEND":
        raise _Barrier(instruction, "await/yield-from send loop has an unexpected shape")
    value = sim.pop()
    kind = "await" if instruction.opname == "GET_AWAITABLE" else "yield_from"
    sim.stack.append(Expr(kind, children=(value,)))
    sim.index = cursor + 1
    for later in sim.instructions[sim.index :]:
        if later.opname == "CLEANUP_THROW":
            sim.skip_from = later.offset if sim.skip_from is None else min(sim.skip_from, later.offset)
            break


def _return_generator(sim: _Simulator, instruction) -> None:
    sim.index += 1
    following = sim.current
    if following is not None and following.opname == "POP_TOP":
        sim.index += 1


_HANDLERS = {
    **{opname: _skip for opname in _NOISE},
    "PUSH_NULL": _push_null,
    "LOAD_CONST": _load_const,
    "LOAD_NAME": _load_name,
    "LOAD_FAST": _load_name,
    "LOAD_FAST_CHECK": _load_name,
    "LOAD_FAST_AND_CLEAR": _load_name,
    "LOAD_GLOBAL": _load_name,
    "LOAD_DEREF": _load_name,
    "LOAD_CLASSDEREF": _load_name,
    "LOAD_ATTR": _load_name,
    "LOAD_ASSERTION_ERROR": _load_name,
    "LOAD_BUILD_CLASS": _load_name,
    "LOAD_CLOSURE": _load_closure,
    "BINARY_OP": _binary,
    "UNARY_NEGATIVE": _unary,
    "UNARY_INVERT": _unary,
    "UNARY_NOT": _unary,
    "COMPARE_OP": _compare,
    "IS_OP": _compare,
    "CONTAINS_OP": _compare,
    "COPY": _copy,
    "SWAP": _swap,
    "POP_TOP": _pop_top,
    "STORE_NAME": _store,
    "STORE_FAST": _store,
    "STORE_GLOBAL": _store,
    "STORE_DEREF": _store,
    "STORE_ATTR": _store,
    "STORE_SUBSCR": _store,
    "DELETE_NAME": _delete,
    "DELETE_FAST": _delete,
    "DELETE_GLOBAL": _delete,
    "DELETE_DEREF": _delete,
    "DELETE_ATTR": _delete,
    "DELETE_SUBSCR": _delete,
    "RETURN_VALUE": _return,
    "RETURN_CONST": _return,
    "RAISE_VARARGS": _raise,
    "BUILD_LIST": _build_collection,
    "BUILD_TUPLE": _build_collection,
    "BUILD_SET": _build_collection,
    "BUILD_MAP": _build_map,
    "BUILD_CONST_KEY_MAP": _build_map,
    "LIST_EXTEND": _extend_collection,
    "SET_UPDATE": _extend_collection,
    "DICT_UPDATE": _extend_collection,
    "DICT_MERGE": _extend_collection,
    "LIST_APPEND": _append_collection,
    "SET_ADD": _append_collection,
    "MAP_ADD": _append_collection,
    "BINARY_SUBSCR": _subscript,
    "BINARY_SLICE": _subscript,
    "BUILD_SLICE": _build_slice,
    "KW_NAMES": _keyword_names,
    "CALL": _call,
    "CALL_FUNCTION_EX": _call_function_ex,
    "CALL_INTRINSIC_1": _intrinsic_1,
    "MAKE_FUNCTION": _make_function,
    "UNPACK_SEQUENCE": _unpack,
    "UNPACK_EX": _unpack,
    "IMPORT_NAME": _import_name,
    "IMPORT_FROM": _import_from,
    "FORMAT_VALUE": _format_value,
    "BUILD_STRING": _build_string,
    "YIELD_VALUE": _yield,
    "GET_AWAITABLE": _await_or_yield_from,
    "GET_YIELD_FROM_ITER": _await_or_yield_from,
    "RETURN_GENERATOR": _return_generator,
}


def reconstruct(code: types.CodeType) -> Reconstruction:
    """Reconstruct the straight-line statements of one code object."""
    instructions = list(dis.get_instructions(code))
    return _Simulator(code=code, instructions=instructions).run()
