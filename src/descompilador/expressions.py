"""Expression, control-flow and definition reconstruction (phases 2 to 4).

The simulator walks one code object in offset order, maintaining a
stack of expression trees instead of values. Loads push leaves,
operators pop their operands and push a combined tree, and stores
turn the top of the stack into a statement. Rendering walks the tree
with Python's operator precedence, so parentheses appear exactly
where removing them would change the meaning.

Short-circuit operators are recognised by their compiler patterns
(``COPY`` + conditional jump for ``and``/``or`` in value position,
``SWAP``/``COPY``/``COMPARE_OP`` for chained comparisons). Statement
level jumps are structured control flow: the parser captures the
region each jump delimits and rebuilds ``if``/``elif``/``else``,
``while`` and ``for`` (with ``else``, ``break`` and ``continue``),
``try``/``except``/``else``/``finally`` from the exception table,
``with``, ``assert`` and conditional expressions. The compiler
duplicates short continuations after a branch instead of jumping to
a merge point; identical statement suffixes on both paths are
recognised as that duplicated continuation and emitted once, after
the construct. Forms whose bytecode does not determine a unique
structured reading (``match``, async iteration, generic type
parameters) stop reconstruction at a reported barrier instead of
being guessed.

Phase 4 splices definitions into the enclosing source. A
``MAKE_FUNCTION`` value stored under a name becomes a ``def`` (or
``async def``) with its signature rebuilt from the code object and
the defaults, keyword defaults and annotations pushed before it;
decorator calls and the ``__build_class__`` call become decorator
lines and ``class`` statements; a lambda renders inline. List, set
and dict comprehensions are inlined by CPython 3.12 (PEP 709) and
are recognised by their saved-variable prologue, while a generator
expression is still a nested code object whose ``for``/``if``/``yield``
nesting is folded back into clauses. Bodies are reconstructed
recursively, so definitions nest to any depth.
"""

from __future__ import annotations

import ast
import dis
import types
from dataclasses import dataclass, field

# Precedence levels, low to high, following the Python grammar.
_PREC_YIELD = 1
_PREC_IFEXP = 2
_PREC_WALRUS = 3
_PREC_OR = 4
_PREC_AND = 5
_PREC_NOT = 6
_PREC_COMPARE = 7
_PREC_BIT_OR = 8
_PREC_BIT_XOR = 9
_PREC_BIT_AND = 10
_PREC_SHIFT = 11
_PREC_ADD = 12
_PREC_MUL = 13
_PREC_UNARY = 14
_PREC_POWER = 15
_PREC_AWAIT = 16
_PREC_POSTFIX = 17
_PREC_ATOM = 18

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
        if self.kind == "ifexp":
            return _PREC_IFEXP
        if self.kind in ("yield", "yield_from"):
            return _PREC_YIELD
        if self.kind == "await":
            return _PREC_AWAIT
        if self.kind in ("call", "attr", "subscript"):
            return _PREC_POSTFIX
        if self.kind == "function" and self.value == "<lambda>":
            return _PREC_YIELD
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
            if self.value == "<lambda>":
                params = _render_parameters(self.extra["code"], self.extra)
                body = self.extra.get("lambda_body", "<unsupported>")
                return f"lambda {params}: {body}" if params else f"lambda: {body}"
            return f"<function {self.value}>"
        if kind == "class":
            return f"<class {self.value}>"
        if kind == "decorated":
            return self.children[0].render()
        if kind == "comprehension":
            return _render_comprehension(self)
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
            if len(args) == 1 and not self.extra and args[0].kind == "comprehension" and args[0].value == "genexpr":
                rendered[0] = rendered[0][1:-1]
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
        if kind == "ifexp":
            body, condition, orelse = self.children
            return (
                f"{body.render(_PREC_IFEXP, strict=True)} if {condition.render(_PREC_OR)} "
                f"else {orelse.render(_PREC_IFEXP)}"
            )
        if kind in ("iterator", "with_exit", "exception"):
            return f"<{kind}>"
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


def _parameter_names(code: types.CodeType):
    """(positional, posonly_count, kwonly, vararg, kwarg) for a code object."""
    positional = list(code.co_varnames[: code.co_argcount])
    kwonly = list(code.co_varnames[code.co_argcount : code.co_argcount + code.co_kwonlyargcount])
    pos = code.co_argcount + code.co_kwonlyargcount
    vararg = kwarg = None
    if code.co_flags & 0x04:  # CO_VARARGS
        vararg = code.co_varnames[pos]
        pos += 1
    if code.co_flags & 0x08:  # CO_VARKEYWORDS
        kwarg = code.co_varnames[pos]
    return positional, code.co_posonlyargcount, kwonly, vararg, kwarg


def _render_parameters(code: types.CodeType, payload: dict) -> str:
    """Rebuild a parameter list from the code object and MAKE_FUNCTION data."""
    positional, posonly, kwonly, vararg, kwarg = _parameter_names(code)
    defaults = payload.get("defaults", ())
    kwdefaults = payload.get("kwdefaults", {})
    annotations = payload.get("annotations", {})

    def render(name: str, default: Expr | None) -> str:
        text = name
        if name in annotations:
            text += f": {annotations[name].render()}"
            if default is not None:
                text += f" = {default.render()}"
        elif default is not None:
            text += f"={default.render()}"
        return text

    parts: list[str] = []
    first_default = len(positional) - len(defaults)
    for index, name in enumerate(positional):
        default = defaults[index - first_default] if index >= first_default else None
        parts.append(render(name, default))
        if posonly and index == posonly - 1:
            parts.append("/")
    if vararg is not None:
        text = f"*{vararg}"
        if vararg in annotations:
            text += f": {annotations[vararg].render()}"
        parts.append(text)
    elif kwonly:
        parts.append("*")
    for name in kwonly:
        parts.append(render(name, kwdefaults.get(name)))
    if kwarg is not None:
        text = f"**{kwarg}"
        if kwarg in annotations:
            text += f": {annotations[kwarg].render()}"
        parts.append(text)
    return ", ".join(parts)


def _render_comprehension(expr: Expr) -> str:
    clauses = []
    for clause in expr.extra:
        if clause[0] == "for":
            _, target, iterable, is_async = clause
            prefix = "async for" if is_async else "for"
            clauses.append(f"{prefix} {target} in {iterable.render(_PREC_OR)}")
        else:
            clauses.append(f"if {clause[1].render(_PREC_OR)}")
    joined = " ".join(clauses)
    if expr.value == "dict":
        key, value = expr.children
        return "{" + f"{key.render(_PREC_WALRUS, strict=True)}: {value.render(_PREC_WALRUS, strict=True)} {joined}" + "}"
    element = expr.children[0].render(_PREC_WALRUS, strict=True)
    if expr.value == "list":
        return f"[{element} {joined}]"
    if expr.value == "set":
        return "{" + f"{element} {joined}" + "}"
    return f"({element} {joined})"  # genexpr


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

    ``complete`` is false when a barrier stopped reconstruction, a
    nested body could not be fully recovered, or a definition value
    never reached a definition position.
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


@dataclass(frozen=True)
class _ExceptionEntry:
    start: int
    end: int
    target: int
    depth: int
    lasti: bool


def _parse_exception_table(code: types.CodeType) -> list[_ExceptionEntry]:
    """Decode ``co_exceptiontable`` (varint quadruples, offsets x2)."""
    data = code.co_exceptiontable
    entries: list[_ExceptionEntry] = []
    pos = 0

    def varint() -> int:
        nonlocal pos
        value = 0
        while True:
            byte = data[pos]
            pos += 1
            value = (value << 6) | (byte & 0x3F)
            if not byte & 0x40:
                return value

    while pos < len(data):
        start = varint() * 2
        end = start + varint() * 2
        target = varint() * 2
        depth_lasti = varint()
        entries.append(_ExceptionEntry(start, end, target, depth_lasti >> 1, bool(depth_lasti & 1)))
    return entries


@dataclass
class _LoopContext:
    kind: str  # "for" or "while"
    body_depth: int  # region depth of the loop body capture
    continue_targets: tuple[int, ...]
    exit_offset: int  # first offset after the loop body (else or merge)
    break_target: int | None = None
    break_continuation: list[Statement] | None = None


@dataclass
class _RegionResult:
    statements: list[Statement]
    terminated: bool
    jump_exit: int | None


@dataclass
class _Simulator:
    code: types.CodeType
    instructions: list
    index: int = 0
    stack: list[Expr] = field(default_factory=list)
    outputs: list[list[Statement]] = field(default_factory=lambda: [[]])
    unsupported: list[Unsupported] = field(default_factory=list)
    stopped: bool = False
    skip_offsets: set[int] = field(default_factory=set)
    pending: _PendingAssignment | None = None
    unpack_groups: dict[int, dict] = field(default_factory=dict)
    next_unpack_group: int = 0
    import_pending: dict | None = None
    keyword_names: tuple[str, ...] | None = None
    limits: list[int | None] = field(default_factory=list)
    region_depth: int = 0
    terminated: bool = False
    jump_exit: int | None = None
    loops: list[_LoopContext] = field(default_factory=list)
    exception_entries: list[_ExceptionEntry] = field(default_factory=list)
    consumed_entries: set[int] = field(default_factory=set)
    offset_index: dict[int, int] = field(default_factory=dict)
    expr_start_offset: int = 0
    at_boundary: bool = True
    # Definition values (function/class/decorated) created in this
    # code object, and the ids of those that reached a definition
    # position; the rest render as placeholders and are reported.
    definition_exprs: list[Expr] = field(default_factory=list)
    consumed_definitions: set[int] = field(default_factory=set)
    # Comprehension variable-restore stores that follow the result
    # store of an immediately assigned comprehension: already
    # accounted for, stepped over as no-ops.
    noop_offsets: set[int] = field(default_factory=set)

    @property
    def statements(self) -> list[Statement]:
        return self.outputs[-1]

    @property
    def region_end(self) -> int | None:
        for limit in reversed(self.limits):
            if limit is not None:
                return limit
        return None

    def __post_init__(self) -> None:
        self.offset_index = {ins.offset: pos for pos, ins in enumerate(self.instructions)}
        self.exception_entries = _parse_exception_table(self.code)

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
        self.at_boundary = True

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
        self.at_boundary = True

    def barrier(self, instruction, reason: str) -> None:
        self.flush_pending()
        self.unsupported.append(Unsupported(instruction.offset, instruction.opname, reason))
        self.stopped = True

    # -- main loop ---------------------------------------------------

    def run(self) -> Reconstruction:
        captured: list[Statement] = []
        try:
            captured = self.process_region(None).statements
        except _Barrier as exc:
            captured = getattr(self, "partial_capture", [])
            if exc.instruction is not None and not self.stopped:
                self.outputs.append(captured)
                try:
                    self.barrier(exc.instruction, exc.reason)
                finally:
                    self.outputs.pop()
        for expr in self.definition_exprs:
            if id(expr) not in self.consumed_definitions:
                self.unsupported.append(
                    Unsupported(
                        expr.extra.get("offset", 0),
                        "MAKE_FUNCTION",
                        f"{expr.value} is not in a definition position; its body is not spliced",
                    )
                )
        residual = tuple(
            expr.render()
            for expr in self.stack
            if expr.kind not in ("null", "iterator", "with_exit", "exception", "saved", "collection")
        )
        return Reconstruction(
            statements=tuple(captured),
            unsupported=tuple(self.unsupported),
            complete=not self.unsupported and not residual,
            residual=residual,
        )

    def process_region(
        self, end_offset: int | None, stop_ops: frozenset[str] = frozenset()
    ) -> _RegionResult:
        """Capture the statements of one region into a fresh list.

        The region ends at ``end_offset``, at an instruction in
        ``stop_ops`` (left unconsumed), at a terminator (return,
        break, continue, raise, or a jump out of the region), or at a
        duplicated-continuation block recorded in ``skip_offsets``.
        """
        capture: list[Statement] = []
        self.outputs.append(capture)
        self.limits.append(end_offset)
        self.region_depth += 1
        saved_terminated, saved_jump_exit = self.terminated, self.jump_exit
        saved_boundary = self.at_boundary
        self.terminated, self.jump_exit = False, None
        self.at_boundary = True
        try:
            while not self.stopped and not self.terminated:
                instruction = self.current
                if instruction is None:
                    break
                if end_offset is not None and instruction.offset >= end_offset:
                    break
                if instruction.opname in stop_ops:
                    break
                if instruction.offset in self.skip_offsets:
                    # Duplicated continuation (chained comparison or
                    # await cleanup): already reconstructed once on
                    # the fallthrough path.
                    self.terminated = True
                    self.jump_exit = instruction.offset
                    break
                self.step()
            self.flush_pending()
            return _RegionResult(capture, self.terminated, self.jump_exit)
        except _Barrier:
            self.flush_pending()
            if self.region_depth == 1:
                self.partial_capture = capture
            raise
        finally:
            self.outputs.pop()
            self.limits.pop()
            self.region_depth -= 1
            self.terminated, self.jump_exit = saved_terminated, saved_jump_exit
            self.at_boundary = saved_boundary

    def process_until(self, target_offset: int) -> None:
        """Step expression instructions until ``target_offset``.

        Used inside expression patterns (short-circuit operands);
        statements emitted on the way belong to the enclosing region.
        """
        self.limits.append(target_offset)
        try:
            while not self.stopped:
                instruction = self.current
                if instruction is None or instruction.offset >= target_offset:
                    return
                if instruction.offset in self.skip_offsets:
                    self.index = len(self.instructions)
                    return
                self.step()
        finally:
            self.limits.pop()

    def step(self) -> None:
        instruction = self.current
        if instruction.offset in self.noop_offsets:
            self.index += 1
            return
        if self.at_boundary and instruction.opname not in _NOISE:
            self.expr_start_offset = instruction.offset
            self.at_boundary = False
        if _consume_with_exit(self, instruction):
            return
        if _try_entry_at(self, instruction) is not None:
            _parse_try(self, instruction)
            return
        handler = _HANDLERS.get(instruction.opname)
        if handler is None:
            self.index += 1
            self.barrier(instruction, _barrier_reason(instruction.opname))
            return
        handler(self, instruction)


def _barrier_reason(opname: str) -> str:
    if opname.startswith("MATCH_") or opname in ("GET_MATCH",):
        return "match statements are not reconstructed yet"
    if opname in ("GET_AITER", "GET_ANEXT", "END_ASYNC_FOR"):
        return "async iteration is not reconstructed yet"
    if opname in ("CALL_INTRINSIC_2", "LOAD_FROM_DICT_OR_GLOBALS"):
        return "generic type parameters are not reconstructed yet"
    return "this instruction form is not reconstructed yet"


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
    """SWAP 2; COPY 2; COMPARE_OP; then one of two continuations.

    Value position: COPY 1; POP_JUMP_IF_FALSE L; POP_TOP, where L
    duplicates the continuation with the false result. Jump context
    (``if a < b < c``): POP_JUMP_IF_FALSE L directly, where L pops
    the middle operand and duplicates the else branch; the final
    comparison is left on the stack for the conditional jump that
    follows it. Either way the middle operand stays on the stack
    for the next comparison.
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
        after = sim.peek(3)
        if compare is None or after is None:
            raise _Barrier(instruction, "chained comparison runs past the code object")
        operators.append(compare.argval)
        if after.opname == "COPY" and after.arg == 1:
            jump = sim.peek(4)
            pop = sim.peek(5)
            if (
                jump is None
                or jump.opname != "POP_JUMP_IF_FALSE"
                or pop is None
                or pop.opname != "POP_TOP"
            ):
                raise _Barrier(instruction, "chained comparison has an unexpected shape")
            sim.skip_offsets.add(jump.argval)
            sim.index += 6
        elif after.opname == "POP_JUMP_IF_FALSE":
            sim.skip_offsets.add(after.argval)
            sim.index += 4
        else:
            raise _Barrier(instruction, "chained comparison has an unexpected shape")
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
    if expr.kind in ("null", "with_exit", "exception"):
        return
    if expr.kind == "iterator":
        following = sim.current
        if following is not None and following.opname == "RETURN_VALUE":
            return  # return cleanup: the value is below the iterator
        _emit_break(sim, instruction)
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
    if expr.kind in ("function", "class", "decorated") and expr.value != "<lambda>":
        # A definition value stored under a plain name is a def/class
        # statement; the body is spliced in here.
        if not target.isidentifier():
            raise _Barrier(instruction, f"definition of {expr.value} stored to {target}")
        sim.flush_pending()
        sim.consumed_definitions.add(id(expr))
        kind = "class_definition" if _definition_inner(expr).kind == "class" else "function_definition"
        sim.emit(kind, _definition_text(sim, expr, target), instruction)
        return
    if target == "__doc__" and expr.kind == "const" and isinstance(expr.value, str):
        sim.emit("docstring", repr(expr.value), instruction)
        return
    # Walrus: the same tree is still on the stack below the copy that
    # was just stored, and the next instruction consumes it as a value
    # rather than storing it again (which would be a chained target).
    following = sim.current
    limit = sim.limits[-1] if sim.limits else None
    if (
        target != "__classcell__"
        and any(item is expr for item in sim.stack)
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
    sim.at_boundary = True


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
    following = sim.current
    trailing_none = expr.kind == "const" and expr.value is None and (
        sim.code.co_name == "<module>"
        or not (sim.code.co_flags & 0x03)  # module and class bodies
        or following is None
        or following.offset in sim.skip_offsets
        or following.opname in ("PUSH_EXC_INFO", "CLEANUP_THROW")
    )
    sim.terminated = True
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
    sim.terminated = True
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
        raise _Barrier(instruction, "collection building at comprehension depth outside a comprehension")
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
            raise _Barrier(instruction, "MAP_ADD at comprehension depth outside a comprehension")
        value, key = sim.pop(), sim.pop()
        collection = sim.stack[-1] if sim.stack else None
        if collection is None or collection.kind != "dict":
            raise _Barrier(instruction, "MAP_ADD target is not a literal being built")
        sim.stack[-1] = Expr("dict", extra=collection.extra + ((key, value),))
    else:
        if instruction.arg != 1:
            raise _Barrier(instruction, "element building at comprehension depth outside a comprehension")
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
    # The slot below the callable is the NULL pushed by
    # PUSH_NULL/LOAD_GLOBAL/LOAD_ATTR, or the self of an unbound
    # method. Three definition patterns reuse that slot instead:
    # a decorator (callable is the definition, slot is the
    # decorator), a generator expression (callable is the iterator,
    # slot is the <genexpr> function) and __build_class__.
    slot = sim.stack.pop() if sim.stack else None
    keywords: tuple = ()
    if sim.keyword_names:
        names = sim.keyword_names
        sim.keyword_names = None
        if len(names) > len(args):
            raise _Barrier(instruction, "KW_NAMES longer than the argument list")
        keywords = tuple(zip(names, args[len(args) - len(names) :]))
        args = args[: len(args) - len(names)]
    sim.index += 1
    if (
        function.kind == "name"
        and function.value == "__build_class__"
        and len(args) >= 2
        and args[0].kind == "function"
        and args[1].kind == "const"
        and isinstance(args[1].value, str)
    ):
        body = args[0]
        sim.consumed_definitions.add(id(body))
        expr = Expr(
            "class",
            args[1].value,
            extra={
                "code": body.extra["code"],
                "bases": tuple(args[2:]),
                "keywords": keywords,
                "offset": instruction.offset,
            },
        )
        sim.definition_exprs.append(expr)
        sim.stack.append(expr)
        return
    if (
        instruction.arg == 0
        and function.kind == "iterator"
        and slot is not None
        and slot.kind == "function"
        and slot.value == "<genexpr>"
    ):
        sim.consumed_definitions.add(id(slot))
        sim.stack.append(_genexpr_comprehension(sim, slot, function.children[0], instruction))
        return
    if (
        instruction.arg == 0
        and function.kind in ("function", "class", "decorated")
        and function.value != "<lambda>"
        and slot is not None
        and slot.kind != "null"
    ):
        sim.consumed_definitions.add(id(function))
        if function.kind == "decorated":
            decorators = (slot,) + function.extra["decorators"]
            inner = function.children[0]
        else:
            decorators = (slot,)
            inner = function
        expr = Expr(
            "decorated",
            inner.value,
            children=(inner,),
            extra={"decorators": decorators, "offset": instruction.offset},
        )
        sim.definition_exprs.append(expr)
        sim.stack.append(expr)
        return
    sim.stack.append(Expr("call", children=(function, *args), extra=keywords))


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
    elif instruction.arg == 4:  # INTRINSIC_ASYNC_GEN_WRAP: yield value, wrapped
        pass
    elif instruction.arg == 2:  # INTRINSIC_IMPORT_STAR
        module = sim.stack[-1] if sim.stack else _NULL
        sim.index += 1
        name = module.value[0] if module.kind == "import_module" else module.render()
        sim.emit("import", f"from {name} import *", instruction)
        return
    else:
        raise _Barrier(instruction, f"intrinsic {instruction.argval} is not reconstructed yet")
    sim.index += 1


def _tuple_items(expr: Expr, instruction) -> tuple[Expr, ...]:
    if expr.kind == "tuple":
        return expr.children
    if expr.kind == "const" and isinstance(expr.value, tuple):
        return tuple(Expr("const", item) for item in expr.value)
    raise _Barrier(instruction, "MAKE_FUNCTION header value is not a tuple")


def _make_function(sim: _Simulator, instruction) -> None:
    code_expr = sim.pop()
    if code_expr.kind != "code":
        raise _Barrier(instruction, "MAKE_FUNCTION without a code constant")
    code = code_expr.extra
    if code.co_name.startswith("<generic parameters"):
        raise _Barrier(instruction, "generic type parameters are not reconstructed yet")
    flags = instruction.arg
    # Pushed in order defaults, kwdefaults, annotations, closure;
    # popped in reverse. They belong to the function header.
    payload: dict = {"code": code, "offset": instruction.offset}
    if flags & 8:
        payload["closure"] = _tuple_items(sim.pop(), instruction)
    if flags & 4:
        items = _tuple_items(sim.pop(), instruction)
        annotations = {}
        for pos in range(0, len(items) - 1, 2):
            if items[pos].kind != "const" or not isinstance(items[pos].value, str):
                raise _Barrier(instruction, "annotation name is not a constant string")
            annotations[items[pos].value] = items[pos + 1]
        payload["annotations"] = annotations
    if flags & 2:
        mapping = sim.pop()
        if mapping.kind != "dict":
            raise _Barrier(instruction, "keyword defaults are not a dict")
        kwdefaults = {}
        for key, value in mapping.extra:
            if key is None or key.kind != "const" or not isinstance(key.value, str):
                raise _Barrier(instruction, "keyword default name is not a constant string")
            kwdefaults[key.value] = value
        payload["kwdefaults"] = kwdefaults
    if flags & 1:
        payload["defaults"] = _tuple_items(sim.pop(), instruction)
    expr = Expr("function", code.co_name, extra=payload)
    sim.index += 1
    if code.co_name == "<lambda>":
        body = reconstruct(code)
        for item in body.unsupported:
            sim.unsupported.append(
                Unsupported(item.offset, item.opname, f"in <lambda>: {item.reason}")
            )
        payload["lambda_body"] = _lambda_body_text(body)
    else:
        sim.definition_exprs.append(expr)
    sim.stack.append(expr)


def _lambda_body_text(body: Reconstruction) -> str:
    if len(body.statements) == 1 and body.statements[0].kind == "return":
        return body.statements[0].text[len("return ") :]
    if not body.statements:
        return "None"
    return "<unsupported>"


def _load_closure(sim: _Simulator, instruction) -> None:
    sim.stack.append(Expr("name", instruction.argval))
    sim.index += 1


def _load_super_attr(sim: _Simulator, instruction) -> None:
    self_expr = sim.pop()
    class_expr = sim.pop()
    sim.pop()  # the super callable itself
    if class_expr.kind == "name" and class_expr.value == "__class__":
        base = Expr("call", children=(Expr("name", "super"),), extra=())
    else:
        base = Expr("call", children=(Expr("name", "super"), class_expr, self_expr), extra=())
    if instruction.arg & 1:
        sim.stack.append(_NULL)
    sim.stack.append(Expr("attr", instruction.argval, (base,)))
    sim.index += 1


def _load_locals(sim: _Simulator, instruction) -> None:
    sim.stack.append(Expr("locals"))
    sim.index += 1


def _load_from_dict(sim: _Simulator, instruction) -> None:
    sim.pop()  # the class namespace dict pushed by LOAD_LOCALS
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
            sim.skip_offsets.add(later.offset)
            break


def _return_generator(sim: _Simulator, instruction) -> None:
    sim.index += 1
    following = sim.current
    if following is not None and following.opname == "POP_TOP":
        sim.index += 1


# -- control-flow reconstruction (phase 3) ----------------------------
#
# Statement-level jumps delimit regions. Each construct parser
# captures the statements of the regions its jumps delimit, then
# emits one multi-line statement. Short continuations duplicated by
# the compiler after a branch are recognised by identical statement
# suffixes and emitted once, after the construct.


def _indent_lines(statements: list[Statement]) -> list[str]:
    if not statements:
        return ["    pass"]
    lines: list[str] = []
    for statement in statements:
        lines.extend(f"    {line}" if line else line for line in statement.text.split("\n"))
    return lines


def _block_text(parts: list[tuple[str, list[Statement]]]) -> str:
    lines: list[str] = []
    for header, body in parts:
        lines.append(header)
        lines.extend(_indent_lines(body))
    return "\n".join(lines)


def _common_suffix(first: list[Statement], second: list[Statement]) -> int:
    count = 0
    while (
        count < len(first)
        and count < len(second)
        and first[-1 - count].text == second[-1 - count].text
    ):
        count += 1
    return count


def _is_terminator(statement: Statement) -> bool:
    return statement.kind in ("return", "raise", "break", "continue")


def _snapshot(sim: _Simulator):
    return (
        len(sim.unsupported),
        set(sim.skip_offsets),
        list(sim.stack),
        [(loop.break_target, loop.break_continuation) for loop in sim.loops],
        sim.pending,
        sim.import_pending,
        dict(sim.unpack_groups),
        list(sim.definition_exprs),
        set(sim.consumed_definitions),
        set(sim.noop_offsets),
    )


def _restore(sim: _Simulator, snapshot) -> None:
    (
        unsupported_len,
        skip_offsets,
        stack,
        loop_state,
        pending,
        import_pending,
        unpack_groups,
        definition_exprs,
        consumed_definitions,
        noop_offsets,
    ) = snapshot
    del sim.unsupported[unsupported_len:]
    sim.skip_offsets = skip_offsets
    sim.stack = stack
    for loop, (break_target, break_continuation) in zip(sim.loops, loop_state):
        loop.break_target = break_target
        loop.break_continuation = break_continuation
    sim.pending = pending
    sim.import_pending = import_pending
    sim.unpack_groups = unpack_groups
    sim.definition_exprs = definition_exprs
    sim.consumed_definitions = consumed_definitions
    sim.noop_offsets = noop_offsets
    sim.stopped = False


def _set_index(sim: _Simulator, offset: int | None) -> None:
    if offset is None:
        sim.index = len(sim.instructions)
    else:
        sim.index = sim.offset_index.get(offset, len(sim.instructions))


def _clean_stack(sim: _Simulator, base_depth: int) -> None:
    del sim.stack[base_depth:]


# Condition chains: a statement-level condition is a sequence of
# expression segments, each ending in a conditional jump. The last
# jump falls through to the body and targets the else branch; earlier
# jumps target the body (``or``), the else branch (``and``), or the
# body with inverted sense (``not`` forms). A jump to an intermediate
# segment, as in ``(a and b) or c``, is reported as a barrier.

_CONDITIONAL_JUMPS = {"POP_JUMP_IF_FALSE", "POP_JUMP_IF_TRUE", "POP_JUMP_IF_NONE", "POP_JUMP_IF_NOT_NONE"}

_SEGMENT_DISQUALIFIERS = {
    "POP_TOP",
    "RETURN_VALUE",
    "RETURN_CONST",
    "DELETE_NAME",
    "DELETE_FAST",
    "DELETE_GLOBAL",
    "DELETE_DEREF",
    "DELETE_ATTR",
    "DELETE_SUBSCR",
    "RAISE_VARARGS",
    "GET_ITER",
    "GET_AITER",
    "BEFORE_WITH",
    "PUSH_EXC_INFO",
    "FOR_ITER",
    "END_FOR",
    "POP_EXCEPT",
    "RERAISE",
    "IMPORT_NAME",
    "IMPORT_FROM",
    "JUMP_FORWARD",
    "JUMP_BACKWARD",
    "JUMP_BACKWARD_NO_INTERRUPT",
    "LOAD_ASSERTION_ERROR",
}


def _scan_condition_segment(sim: _Simulator, start_index: int):
    """Return the jump index if the segment is a condition segment.

    A condition segment only builds one expression value and ends in
    a conditional jump. Anything that emits a statement, starts a
    loop/try/with, or is an ``assert`` makes it a final segment.
    """
    if start_index < len(sim.instructions) and sim.instructions[start_index].opname == "NOP":
        return None
    depth = 0
    pos = start_index
    while pos < len(sim.instructions):
        instruction = sim.instructions[pos]
        opname = instruction.opname
        if opname in _CONDITIONAL_JUMPS:
            following = sim.instructions[pos + 1] if pos + 1 < len(sim.instructions) else None
            if following is not None and following.opname == "LOAD_ASSERTION_ERROR":
                return None
            if depth != 1:
                return None
            # A while loop starting here jumps back to the offset
            # after this jump; that is a body, not a condition chain.
            body_offset = following.offset if following else None
            target = instruction.argval
            back_jumps = []
            for later_index in range(pos + 1, len(sim.instructions)):
                later = sim.instructions[later_index]
                if target is not None and later.offset >= target:
                    break
                if later.opname in ("JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT") and later.argval == body_offset:
                    back_jumps.append(later_index)
            if back_jumps:
                # A while loop starting here jumps back to the body
                # offset; that is a body, not a condition chain,
                # unless the re-evaluation before a backward jump
                # is a longer condition chain ending with this
                # segment (while a and b / while a or b).
                chain_evidence = False
                for later_index in back_jumps:
                    reeval_start = later_index - (pos - start_index + 1)
                    before = sim.instructions[reeval_start - 1] if reeval_start > 0 else None
                    if before is not None and before.opname in (
                        "JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT"
                    ) and before.argval == body_offset:
                        chain_evidence = True
                    elif (
                        before is not None
                        and before.opname in _CONDITIONAL_JUMPS
                        and before.argval in (target, body_offset)
                    ):
                        chain_evidence = True
                if not chain_evidence:
                    return None
            return pos
        if opname in _SEGMENT_DISQUALIFIERS or opname.startswith("MATCH_"):
            return None
        if opname in _STORE_OPS:
            previous = sim.instructions[pos - 1] if pos > start_index else None
            if previous is None or previous.opname != "COPY":
                return None
        if opname == "COPY" and instruction.arg == 1:
            jump = sim.instructions[pos + 1] if pos + 1 < len(sim.instructions) else None
            pop = sim.instructions[pos + 2] if pos + 2 < len(sim.instructions) else None
            if (
                jump is not None
                and jump.opname in ("POP_JUMP_IF_FALSE", "POP_JUMP_IF_TRUE")
                and pop is not None
                and pop.opname == "POP_TOP"
            ):
                # Value-position and/or inside the segment.
                depth -= 1
                pos += 3
                continue
        if any(entry.start == instruction.offset and id(entry) not in sim.consumed_entries for entry in sim.exception_entries):
            # A try/with body starts inside the segment. The entry
            # for an enclosing construct was already consumed.
            handler = sim.instructions[sim.offset_index.get(entry.target, -1)] if entry.target in sim.offset_index else None
            if handler is not None and handler.opname == "PUSH_EXC_INFO":
                return None
        try:
            depth += dis.stack_effect(instruction.opcode, instruction.arg)
        except (ValueError, IndexError):
            return None
        if depth < 0:
            return None
        pos += 1
    return None


def _jump_sense(instruction, expr: Expr) -> tuple[bool, Expr]:
    """Normalise a conditional jump to (jump-when-true, condition)."""
    if instruction.opname == "POP_JUMP_IF_TRUE":
        return True, expr
    if instruction.opname == "POP_JUMP_IF_FALSE":
        return False, expr
    if instruction.opname == "POP_JUMP_IF_NOT_NONE":
        return False, Expr("compare", ("is",), (expr, Expr("const", None)))
    # POP_JUMP_IF_NONE
    return False, Expr("compare", ("is not",), (expr, Expr("const", None)))


def _negate(expr: Expr) -> Expr:
    if expr.kind == "unary" and expr.value == "not":
        return expr.children[0]
    if expr.kind == "compare" and len(expr.value) == 1:
        flipped = {"is": "is not", "is not": "is", "in": "not in", "not in": "in"}.get(expr.value[0])
        if flipped is not None:
            return Expr("compare", (flipped,), expr.children)
    return Expr("unary", "not", (expr,))


def _combine_boolop(operator: str, left: Expr, right: Expr) -> Expr:
    # De Morgan: (not a) or (not b) is not (a and b), and dually.
    if (
        left.kind == "unary"
        and left.value == "not"
        and right.kind == "unary"
        and right.value == "not"
    ):
        inner = "and" if operator == "or" else "or"
        return Expr("unary", "not", (_combine_boolop(inner, left.children[0], right.children[0]),))
    operands: list[Expr] = []
    for side in (left, right):
        if side.kind == "boolop" and side.value == operator:
            operands.extend(side.children)
        else:
            operands.append(side)
    return Expr("boolop", operator, tuple(operands))


@dataclass
class _Condition:
    expr: Expr
    body_offset: int
    else_offset: int
    start_offset: int
    inverted: bool = False
    raw_expr: Expr | None = None


def _parse_condition(sim: _Simulator, first_expr: Expr, first_jump) -> _Condition:
    """Consume a condition chain; index ends at the body offset."""
    start_offset = getattr(sim, "expr_start_offset", first_jump.offset)
    jumps = [first_jump]
    exprs = [first_expr]
    # Pre-scan the chain so an unsupported boolean circuit is a
    # barrier before any of its segments are consumed.
    pos = sim.index + 1
    while True:
        segment_jump = _scan_condition_segment(sim, pos)
        if segment_jump is None:
            break
        candidate = sim.instructions[segment_jump]
        # A nested if/while condition segment jumps to its own
        # else/exit, not to this chain's body or else. Only include
        # segments whose target aligns with a target already seen,
        # or whose fallthrough is a target already seen (or).
        known_targets = {jump.argval for jump in jumps}
        fallthrough = (
            sim.instructions[segment_jump + 1].offset
            if segment_jump + 1 < len(sim.instructions)
            else None
        )
        if candidate.argval not in known_targets and fallthrough not in known_targets:
            # First segment of an and/or chain: its target is the
            # else branch, which the first jump also targets, or
            # the first jump targets the body (its fallthrough).
            # a and (b or c): b jumps to the body, which is only
            # known once the following segment (c) is seen jumping
            # to the else branch.
            lookahead = _scan_condition_segment(sim, segment_jump + 1)
            lookahead_jump = sim.instructions[lookahead] if lookahead is not None else None
            lookahead_fallthrough = (
                sim.instructions[lookahead + 1].offset
                if lookahead is not None and lookahead + 1 < len(sim.instructions)
                else None
            )
            if not (
                lookahead_jump is not None
                and (
                    lookahead_jump.argval in known_targets
                    or lookahead_fallthrough == candidate.argval
                )
            ):
                break
        jumps.append(candidate)
        pos = segment_jump + 1
    senses = []
    for jump, expr in zip(jumps, exprs + [None] * (len(jumps) - 1)):
        senses.append(_jump_sense(jump, expr if expr is not None else Expr("name", "?"))[0])

    def combine(index: int, built: list[Expr]):
        """Return (expr, body_offset, else_offset) or None."""
        jump = jumps[index]
        sense = senses[index]
        target = jump.argval
        fallthrough = sim.instructions[sim.offset_index[jump.offset] + 1].offset
        if index == len(jumps) - 1:
            expr = built[index] if not sense else _negate(built[index])
            return expr, fallthrough, target
        rest = combine(index + 1, built)
        if rest is None:
            return None
        rest_expr, body_offset, else_offset = rest
        if not sense and target == else_offset:
            return _combine_boolop("and", built[index], rest_expr), body_offset, else_offset
        if sense and target == body_offset:
            return _combine_boolop("or", built[index], rest_expr), body_offset, else_offset
        if not sense and target == body_offset:
            return _combine_boolop("or", _negate(built[index]), rest_expr), body_offset, else_offset
        if sense and target == else_offset:
            return _combine_boolop("and", _negate(built[index]), rest_expr), body_offset, else_offset
        return None

    placeholders = [first_expr] + [Expr("name", "?")] * (len(jumps) - 1)
    if combine(0, placeholders) is None:
        raise _Barrier(first_jump, "compound condition with an intermediate jump is not reconstructed yet")
    # Evaluate the remaining segments for real.
    sim.index += 1
    for jump in jumps[1:]:
        while sim.current is not None and sim.current.offset < jump.offset:
            sim.step()
            if sim.stopped:
                raise _Barrier(jump, "condition segment could not be reconstructed")
        exprs.append(sim.pop())
        sim.index += 1  # consume the jump
    built = [_jump_sense(jump, expr)[1] for jump, expr in zip(jumps, exprs)]
    expr, body_offset, else_offset = combine(0, built)
    inverted = len(jumps) == 1 and senses[0]
    return _Condition(
        expr, body_offset, else_offset, start_offset,
        inverted=inverted, raw_expr=built[0] if inverted else None,
    )


def _scan_expression_segment(sim: _Simulator, start_offset: int, limit_offset: int):
    """Scan an expression-only segment ending in JUMP_FORWARD.

    Returns (merge_offset, jump_offset) or None.
    """
    depth = 0
    pos = sim.offset_index.get(start_offset)
    if pos is None:
        return None
    while pos < len(sim.instructions):
        instruction = sim.instructions[pos]
        if instruction.offset >= limit_offset:
            return None
        if instruction.opname == "JUMP_FORWARD":
            if depth == 1 and instruction.argval > limit_offset:
                return instruction.argval, instruction.offset
            return None
        if instruction.opname in _SEGMENT_DISQUALIFIERS or instruction.opname in _CONDITIONAL_JUMPS:
            # A conditional jump may be a nested conditional
            # expression or a short-circuit operator; both are
            # handled by stepping, but then the merge is not
            # statically known here.
            if instruction.opname == "COPY":
                pass
            return None
        if instruction.opname == "COPY" and instruction.arg == 1:
            jump = sim.instructions[pos + 1] if pos + 1 < len(sim.instructions) else None
            pop = sim.instructions[pos + 2] if pos + 2 < len(sim.instructions) else None
            if (
                jump is not None
                and jump.opname in ("POP_JUMP_IF_FALSE", "POP_JUMP_IF_TRUE")
                and pop is not None
                and pop.opname == "POP_TOP"
            ):
                depth -= 1
                pos += 3
                continue
        try:
            depth += dis.stack_effect(instruction.opcode, instruction.arg)
        except (ValueError, IndexError):
            return None
        if depth < 0:
            return None
        pos += 1
    return None


def _emit_break(sim: _Simulator, instruction) -> None:
    if not sim.loops:
        raise _Barrier(instruction, "break outside a reconstructed loop")
    loop = sim.loops[-1]
    sim.emit("break", "break", instruction)
    sim.terminated = True
    following = sim.current
    if (
        following is not None
        and following.opname == "JUMP_FORWARD"
        and following.argval >= loop.exit_offset
    ):
        loop.break_target = following.argval
        sim.index += 1
        return
    # Duplicated continuation: capture it with this loop popped, so
    # break/continue inside it bind to an outer loop.
    region_end = sim.region_end
    if region_end is not None and sim.current is not None and sim.current.offset >= region_end:
        # Handler excursion: the duplicated continuation lies past
        # the enclosing region end.
        region_end = None
    sim.loops.pop()
    try:
        capture = sim.process_region(region_end)
    finally:
        sim.loops.append(loop)
    loop.break_continuation = capture.statements
    sim.terminated = True


def _finish_loop(
    sim: _Simulator,
    header: str,
    body: list[Statement],
    else_offset: int,
    loop: _LoopContext,
    instruction,
    base_depth: int,
) -> None:
    """Emit a loop, resolving its else branch and continuation."""
    _clean_stack(sim, base_depth)
    region_end = sim.region_end
    else_statements: list[Statement] = []
    continuation: list[Statement] = []
    if loop.break_target is not None:
        _set_index(sim, else_offset)
        else_statements = sim.process_region(loop.break_target).statements
        _set_index(sim, loop.break_target)
    elif loop.break_continuation is not None:
        _set_index(sim, else_offset)
        captured = sim.process_region(region_end).statements
        tail = loop.break_continuation
        if tail and len(captured) >= len(tail) and [s.text for s in captured[-len(tail) :]] == [s.text for s in tail]:
            else_statements = captured[: -len(tail)]
            continuation = tail
        else:
            else_statements = captured
            continuation = tail
        if region_end is not None:
            _set_index(sim, region_end)
        else:
            sim.index = len(sim.instructions)
    else:
        _set_index(sim, else_offset)
    parts = [(header, body)]
    if else_statements:
        parts.append(("else:", else_statements))
    sim.emit(loop.kind, _block_text(parts), instruction)
    for statement in continuation:
        sim.statements.append(statement)
    if continuation and _is_terminator(continuation[-1]):
        sim.terminated = True
    elif region_end is not None and sim.current is not None and sim.current.offset >= region_end:
        sim.terminated = True
        sim.jump_exit = region_end


def _conditional_jump(sim: _Simulator, instruction) -> None:
    sim.flush_pending()
    base_depth = len(sim.stack) - 1
    expr = sim.pop()
    following = sim.peek(1)
    if (
        instruction.opname == "POP_JUMP_IF_TRUE"
        and following is not None
        and following.opname == "LOAD_ASSERTION_ERROR"
    ):
        _parse_assert(sim, instruction, expr)
        return
    condition = _parse_condition(sim, expr, instruction)
    # Conditional expression: both branches only build a value and
    # the true branch jumps over the else branch to a merge point.
    scanned = _scan_expression_segment(sim, condition.body_offset, condition.else_offset)
    if scanned is not None:
        merge_offset, jump_offset = scanned
        _set_index(sim, condition.body_offset)
        while sim.current is not None and sim.current.offset < jump_offset:
            sim.step()
        true_expr = sim.pop()
        sim.index += 1  # JUMP_FORWARD to the merge point
        _set_index(sim, condition.else_offset)
        while sim.current is not None and sim.current.offset < merge_offset:
            sim.step()
            if sim.stopped:
                return
        if len(sim.stack) != base_depth + 1:
            raise _Barrier(instruction, "conditional expression branches left an unexpected stack")
        false_expr = sim.pop()
        sim.stack.append(Expr("ifexp", children=(true_expr, condition.expr, false_expr)))
        _set_index(sim, merge_offset)
        return
    if len(sim.stack) != base_depth:
        raise _Barrier(
            instruction,
            "conditional expression without a merge jump is not reconstructed yet",
        )
    # While loop: a backward jump to the body start, immediately
    # preceded by a re-evaluation of the same condition.
    while_body_end = _while_body_end(sim, condition)
    if while_body_end is not None:
        _parse_while(sim, instruction, condition, while_body_end, base_depth)
        return
    if condition.inverted and _parse_inverted_if(sim, instruction, condition, base_depth):
        return
    _parse_if(sim, instruction, condition, base_depth)


def _parse_assert(sim: _Simulator, instruction, expr: Expr) -> None:
    target = instruction.argval
    sim.index += 2  # the jump and LOAD_ASSERTION_ERROR
    message = None
    if sim.current is not None and sim.current.opname != "RAISE_VARARGS":
        base_depth = len(sim.stack)
        while sim.current is not None and not (
            sim.current.opname == "CALL"
            and sim.peek(1) is not None
            and sim.peek(1).opname == "RAISE_VARARGS"
        ):
            sim.step()
        if len(sim.stack) != base_depth + 1:
            raise _Barrier(instruction, "assert message left an unexpected stack")
        message = sim.pop()
        sim.index += 1  # CALL AssertionError(message)
    sim.index += 1  # RAISE_VARARGS
    text = f"assert {expr.render()}"
    if message is not None:
        text += f", {message.render()}"
    sim.emit("assert", text, instruction)
    _set_index(sim, target)


def _while_body_end(sim: _Simulator, condition: _Condition) -> int | None:
    """Offset where the while body ends, if this is a while loop."""
    if condition.else_offset <= condition.body_offset:
        return None
    body_index = sim.offset_index.get(condition.body_offset)
    else_index = sim.offset_index.get(condition.else_offset)
    if body_index is None or else_index is None:
        return None
    start_index = sim.offset_index.get(condition.start_offset, body_index)
    condition_sequence = [
        (ins.opname, ins.arg if ins.opname not in _CONDITIONAL_JUMPS else None)
        for ins in sim.instructions[start_index:body_index]
    ]
    if not condition_sequence:
        return None
    for pos in range(else_index - 1, body_index - 1, -1):
        instruction = sim.instructions[pos]
        if instruction.opname not in ("JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT"):
            continue
        body_instruction = sim.instructions[body_index]
        jump_targets = {condition.body_offset}
        if body_instruction.opname == "JUMP_FORWARD":
            jump_targets.add(body_instruction.argval)
        if instruction.argval not in jump_targets:
            continue
        reeval_start = pos - len(condition_sequence)
        if reeval_start < body_index:
            continue
        sequence = [
            (ins.opname, ins.arg if ins.opname not in _CONDITIONAL_JUMPS else None)
            for ins in sim.instructions[reeval_start:pos]
        ]
        if sequence == condition_sequence:
            return sim.instructions[reeval_start].offset
    # The re-evaluation of an or-condition is compiled in a
    # transformed shape; fall back to the while line: re-evaluation
    # instructions carry it, body statements do not.
    condition_line = sim.instructions[start_index].starts_line
    if condition_line is None:
        return None
    for pos in range(else_index - 1, body_index - 1, -1):
        instruction = sim.instructions[pos]
        if instruction.opname not in ("JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT"):
            continue
        body_instruction = sim.instructions[body_index]
        jump_targets = {condition.body_offset}
        if body_instruction.opname == "JUMP_FORWARD":
            jump_targets.add(body_instruction.argval)
        if instruction.argval not in jump_targets:
            continue
        start = pos - 1
        while start >= body_index:
            candidate = sim.instructions[start]
            if candidate.starts_line not in (condition_line, None):
                break
            if candidate.opname in _STORE_OPS or candidate.opname in (
                "POP_TOP", "RETURN_VALUE", "RETURN_CONST",
                "DELETE_NAME", "DELETE_FAST",
            ):
                break
            start -= 1
        reeval = sim.instructions[start + 1 : pos]
        if any(
            ins.opname in _CONDITIONAL_JUMPS and ins.argval == condition.else_offset
            for ins in reeval
        ):
            return sim.instructions[start + 1].offset
    return None


def _parse_while(sim, instruction, condition: _Condition, body_end: int, base_depth: int) -> None:
    loop = _LoopContext(
        kind="while",
        body_depth=sim.region_depth + 1,
        continue_targets=(condition.start_offset, condition.body_offset),
        exit_offset=condition.else_offset,
    )
    sim.loops.append(loop)
    try:
        body = sim.process_region(body_end)
    finally:
        sim.loops.pop()
    statements = body.statements
    if body.jump_exit is not None and body.jump_exit >= condition.else_offset and not (
        statements and statements[-1].kind == "break"
    ):
        statements = statements + [Statement("break", "break", instruction.starts_line, instruction.offset)]
        if loop.break_target is None and loop.break_continuation is None:
            loop.break_target = body.jump_exit
    header = f"while {condition.expr.render()}:"
    _finish_loop(sim, header, statements, condition.else_offset, loop, instruction, base_depth)


def _parse_inverted_if(sim, instruction, condition: _Condition, base_depth: int) -> bool:
    """``if cond: <terminator>`` compiled with the jump inverted.

    The compiler jumps over the fallthrough rest to a break, return
    or continue block. When the target block is a single terminator,
    render the direct form and treat the fallthrough as the
    continuation after the if.
    """
    region_end = sim.region_end
    snapshot = _snapshot(sim)
    _set_index(sim, condition.else_offset)
    target = sim.process_region(region_end)
    target_end = sim.current.offset if sim.current else None
    if len(target.statements) != 1 or not _is_terminator(target.statements[0]):
        _restore(sim, snapshot)
        _set_index(sim, condition.body_offset)
        return False
    sim.stack = list(snapshot[2])
    _set_index(sim, condition.body_offset)
    fallthrough = sim.process_region(condition.else_offset)
    _clean_stack(sim, base_depth)
    continuation = list(fallthrough.statements)
    if (
        continuation
        and continuation[-1].kind == "continue"
        and sim.loops
        and fallthrough.jump_exit in sim.loops[-1].continue_targets
    ):
        continuation.pop()
    header = f"if {condition.raw_expr.render()}:"
    sim.emit("if", _block_text([(header, target.statements)]), instruction)
    for statement in continuation:
        sim.statements.append(statement)
    if fallthrough.jump_exit is not None and fallthrough.jump_exit > condition.else_offset:
        resume = fallthrough.jump_exit
    else:
        resume = target_end
    if resume is not None:
        _set_index(sim, resume)
    if continuation and _is_terminator(continuation[-1]):
        sim.terminated = True
    elif region_end is not None and (resume is None or resume >= region_end):
        sim.terminated = True
        sim.jump_exit = region_end
    elif fallthrough.terminated and fallthrough.jump_exit is not None and fallthrough.jump_exit <= condition.else_offset:
        sim.terminated = True
        sim.jump_exit = fallthrough.jump_exit
    return True


def _parse_if(sim, instruction, condition: _Condition, base_depth: int) -> None:
    region_end = sim.region_end
    body = sim.process_region(condition.else_offset)
    _clean_stack(sim, base_depth)
    header = f"if {condition.expr.render()}:"
    if body.jump_exit is not None and body.jump_exit > condition.else_offset:
        merge = body.jump_exit
        _set_index(sim, condition.else_offset)
        else_statements = sim.process_region(merge).statements
        _clean_stack(sim, base_depth)
        _emit_if(sim, instruction, header, body.statements, else_statements)
        _set_index(sim, merge)
        if region_end is not None and merge >= region_end:
            sim.terminated = True
            sim.jump_exit = merge
        return
    if body.terminated:
        # Either an else branch followed by a duplicated
        # continuation, or simply the continuation. Capture it
        # speculatively; identical suffixes decide.
        snapshot = _snapshot(sim)
        _set_index(sim, condition.else_offset)
        captured = sim.process_region(region_end).statements
        _clean_stack(sim, base_depth)
        suffix = _common_suffix(body.statements, captured)
        if suffix and all(
            statement.kind in ("break", "continue") for statement in captured[-suffix:]
        ):
            suffix = 0
        if suffix:
            body_statements = body.statements[:-suffix]
            else_statements = captured[:-suffix]
            continuation = captured[-suffix:]
            _emit_if(sim, instruction, header, body_statements, else_statements)
            for statement in continuation:
                sim.statements.append(statement)
            if region_end is not None:
                _set_index(sim, region_end)
            if continuation and _is_terminator(continuation[-1]):
                sim.terminated = True
            elif region_end is not None:
                sim.terminated = True
                sim.jump_exit = region_end
            return
        # Both branches ending in an implicit return (module level,
        # or a duplicated trailing return) means the captured
        # region really is the else branch, not the continuation:
        # treating it as continuation would run it on both paths.
        body_last = sim.instructions[sim.offset_index[condition.else_offset] - 1]
        else_last_index = sim.index - 1
        else_last = sim.instructions[else_last_index] if else_last_index >= 0 else None
        if (
            body_last.opname in ("RETURN_CONST", "RETURN_VALUE")
            and else_last is not None
            and else_last.opname in ("RETURN_CONST", "RETURN_VALUE")
            and not (body.statements and _is_terminator(body.statements[-1]))
        ):
            _emit_if(sim, instruction, header, body.statements, captured)
            if region_end is not None:
                _set_index(sim, region_end)
            sim.terminated = True
            sim.jump_exit = region_end
            return
        _restore(sim, snapshot)
        _emit_if(sim, instruction, header, body.statements, [])
        _set_index(sim, condition.else_offset)
        return
    _emit_if(sim, instruction, header, body.statements, [])
    _set_index(sim, condition.else_offset)


def _emit_if(sim, instruction, header, body, else_statements) -> None:
    if else_statements and len(else_statements) == 1 and else_statements[0].kind == "if":
        nested = else_statements[0].text.split("\n")
        lines = [header, *_indent_lines(body), "el" + nested[0], *nested[1:]]
        sim.emit("if", "\n".join(lines), instruction)
        return
    parts = [(header, body)]
    if else_statements:
        parts.append(("else:", else_statements))
    sim.emit("if", _block_text(parts), instruction)


def _jump_forward(sim: _Simulator, instruction) -> None:
    target = instruction.argval
    sim.index += 1
    if sim.loops:
        loop = sim.loops[-1]
        if target >= loop.exit_offset and sim.region_depth > loop.body_depth:
            # Break with a jump to the merge point after the loop.
            sim.emit("break", "break", instruction)
            loop.break_target = target
            sim.terminated = True
            return
    region_end = sim.region_end
    if region_end is not None and target >= region_end:
        sim.terminated = True
        sim.jump_exit = target
        return
    # Jump to a merge point inside the region (chained comparisons,
    # conditional expressions already handled, short branches).
    _set_index(sim, target)


def _jump_backward(sim: _Simulator, instruction) -> None:
    target = instruction.argval
    sim.index += 1
    if sim.loops:
        loop = sim.loops[-1]
        if target in loop.continue_targets:
            if sim.region_depth > loop.body_depth:
                sim.emit("continue", "continue", instruction)
            # At body depth this is the loop-back jump itself, or an
            # explicit continue as the last body statement; either
            # way the body region ends here.
            sim.terminated = True
            sim.jump_exit = target
            return
    raise _Barrier(instruction, "backward jump outside a reconstructed loop")


def _get_iter(sim: _Simulator, instruction) -> None:
    prologue = _comprehension_prologue(sim)
    if prologue is not None:
        _parse_comprehension(sim, instruction, prologue)
        return
    iterable = sim.pop()
    sim.stack.append(Expr("iterator", children=(iterable,)))
    sim.index += 1


def _for_iter(sim: _Simulator, instruction) -> None:
    if not sim.stack or sim.stack[-1].kind != "iterator":
        raise _Barrier(instruction, "FOR_ITER without an iterator")
    _parse_for(sim, instruction)


def _parse_for_target(sim: _Simulator, instruction) -> str:
    """Consume the target store after FOR_ITER; return its text."""
    sim.stack.append(Expr("name", "<item>"))
    outputs_before = len(sim.outputs)
    capture: list[Statement] = []
    sim.outputs.append(capture)
    try:
        while True:
            current = sim.current
            if current is None:
                raise _Barrier(instruction, "for loop target runs past the code object")
            if capture and sim.pending is None:
                break
            if current.opname in ("UNPACK_SEQUENCE", "UNPACK_EX") or current.opname in _STORE_OPS or (
                capture == [] and current.opname.startswith("LOAD_")
            ):
                sim.step()
                sim.flush_pending()
                if capture:
                    break
                continue
            break
    finally:
        sim.outputs.pop()
    if len(capture) != 1 or not capture[0].text.endswith(" = <item>"):
        raise _Barrier(instruction, "for loop target form is not reconstructed yet")
    return capture[0].text[: -len(" = <item>")]


def _parse_for(sim: _Simulator, instruction) -> None:
    sim.flush_pending()
    iterator = sim.stack[-1]
    iterable = iterator.children[0]
    end_for_offset = instruction.argval
    base_depth = len(sim.stack) - 1
    sim.index += 1
    target = _parse_for_target(sim, instruction)
    loop = _LoopContext(
        kind="for",
        body_depth=sim.region_depth + 1,
        continue_targets=(instruction.offset,),
        exit_offset=end_for_offset + 2,
    )
    sim.loops.append(loop)
    try:
        body = sim.process_region(end_for_offset)
    finally:
        sim.loops.pop()
    header = f"for {target} in {iterable.render()}:"
    _finish_loop(sim, header, body.statements, end_for_offset + 2, loop, instruction, base_depth)


def _end_for(sim: _Simulator, instruction) -> None:
    if sim.stack and sim.stack[-1].kind == "iterator":
        sim.stack.pop()
    sim.index += 1
    sim.terminated = True
    sim.jump_exit = instruction.offset


def _nop(sim: _Simulator, instruction) -> None:
    # while True: a jump-target NOP whose body jumps back to it.
    following = sim.peek(1)
    try_starts_next = following is not None and any(
        entry.start == following.offset and id(entry) not in sim.consumed_entries
        for entry in sim.exception_entries
    )
    if following is not None and following.is_jump_target and not try_starts_next:
        region_end = sim.region_end
        back_jumps = [
            ins
            for ins in sim.instructions[sim.index + 1 :]
            if ins.opname in ("JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT")
            and ins.argval in (instruction.offset, following.offset)
            and (region_end is None or ins.offset < region_end)
        ]
        already_loop = any(
            instruction.offset in loop.continue_targets or following.offset in loop.continue_targets
            for loop in sim.loops
        )
        if back_jumps and not already_loop:
            _parse_while_true(sim, instruction, back_jumps[-1])
            return
    # Break in a while loop: NOP followed by the duplicated
    # continuation, which also appears after the loop exit.
    if sim.loops and sim.loops[-1].kind == "while":
        loop = sim.loops[-1]
        region_end = sim.region_end
        if (
            following is not None
            and region_end is not None
            and following.offset < region_end
            and _matches_after_loop(sim, following.offset, region_end, loop.exit_offset)
        ):
            sim.index += 1
            _emit_break(sim, instruction)
            return
    sim.index += 1


def _matches_after_loop(sim, start_offset: int, end_offset: int, exit_offset: int) -> bool:
    sequence = [
        (ins.opname, ins.arg)
        for ins in sim.instructions
        if start_offset <= ins.offset < end_offset
    ]
    if not sequence:
        return False
    tail = [(ins.opname, ins.arg) for ins in sim.instructions if ins.offset >= exit_offset]
    return any(tail[pos : pos + len(sequence)] == sequence for pos in range(len(tail) - len(sequence) + 1))


def _parse_while_true(sim, instruction, last_back_jump) -> None:
    base_depth = len(sim.stack)
    body_start = sim.peek(1).offset
    # The body ends at the final backward jump, unless it always
    # leaves through break/return, in which case it runs to the
    # enclosing region end and the break capture resolves the rest.
    region_end = sim.region_end
    body_end = last_back_jump.offset if last_back_jump.argval == body_start else region_end
    loop = _LoopContext(
        kind="while",
        body_depth=sim.region_depth + 1,
        continue_targets=(instruction.offset, body_start),
        exit_offset=body_end if body_end is not None else (region_end or body_start),
    )
    sim.index += 1
    sim.loops.append(loop)
    try:
        body = sim.process_region(body_end)
    finally:
        sim.loops.pop()
    else_offset = (last_back_jump.offset + 2) if body_end == last_back_jump.offset else (region_end or body_start)
    loop.exit_offset = else_offset
    _finish_loop(sim, "while True:", body.statements, else_offset, loop, instruction, base_depth)


def _consume_with_exit(sim: _Simulator, instruction, force: bool = False) -> bool:
    """Consume an inline ``__exit__(None, None, None)`` sequence."""
    if instruction.opname != "LOAD_CONST" or instruction.argval is not None:
        return False
    if not force and not any(expr.kind == "with_exit" for expr in sim.stack):
        return False
    pattern = ["LOAD_CONST", "LOAD_CONST", "CALL", "POP_TOP"]
    for ahead, opname in enumerate(pattern, start=1):
        following = sim.peek(ahead)
        if following is None or following.opname != opname:
            return False
        if opname == "LOAD_CONST" and following.argval is not None:
            return False
    if sim.peek(3).arg != 2:
        return False
    # The exit method is the callable; a return value may sit above
    # it after a SWAP. Remove the marker, keep everything else.
    for pos in range(len(sim.stack) - 1, -1, -1):
        if sim.stack[pos].kind == "with_exit":
            del sim.stack[pos]
            break
    sim.index += 5
    return True


def _before_with(sim: _Simulator, instruction) -> None:
    sim.flush_pending()
    items: list[tuple[Expr, str | None]] = []
    base_depth = len(sim.stack) - 1
    while True:
        manager = sim.pop()
        sim.index += 1  # BEFORE_WITH
        sim.stack.append(Expr("with_exit", children=(manager,)))
        target = None
        current = sim.current
        if current is not None and current.opname == "POP_TOP":
            sim.index += 1
        elif current is not None and (current.opname in _STORE_OPS or current.opname.startswith("UNPACK")):
            # Reuse the assignment capture with a placeholder value.
            sim.stack.append(Expr("name", "<item>"))
            capture: list[Statement] = []
            sim.outputs.append(capture)
            try:
                while not capture:
                    sim.step()
                    sim.flush_pending()
            finally:
                sim.outputs.pop()
            if len(capture) != 1 or not capture[0].text.endswith(" = <item>"):
                raise _Barrier(instruction, "with target form is not reconstructed yet")
            target = capture[0].text[: -len(" = <item>")]
        else:
            raise _Barrier(instruction, "with target form is not reconstructed yet")
        items.append((manager, target))
        # Another with item follows if the next segment only builds
        # a manager value and ends in BEFORE_WITH.
        if _scan_with_item(sim):
            while sim.current is not None and sim.current.opname != "BEFORE_WITH":
                sim.step()
            continue
        break
    # Body region: the exception entry covering the body points at
    # the WITH_EXCEPT_START handler.
    body_start = sim.current.offset if sim.current else 0
    entry = None
    for candidate in sim.exception_entries:
        if candidate.start <= body_start <= candidate.end and candidate.target in sim.offset_index:
            handler = sim.instructions[sim.offset_index[candidate.target]]
            following = sim.instructions[sim.offset_index[candidate.target] + 1]
            if handler.opname == "PUSH_EXC_INFO" and following.opname == "WITH_EXCEPT_START":
                if entry is None or candidate.start > entry.start:
                    entry = candidate
    if entry is None:
        raise _Barrier(instruction, "with body has no exception-table entry")
    body_end = entry.end
    for candidate in sim.exception_entries:
        if candidate.target == entry.target and candidate.start < entry.target:
            sim.consumed_entries.add(id(candidate))
            body_end = max(body_end, candidate.end)
    body = sim.process_region(body_end)
    statements = list(body.statements)
    # Consume the inline exit sequence(s), then a return that was
    # waiting below them belongs inside the with body.
    while sim.current is not None:
        if _consume_with_exit(sim, sim.current, force=True):
            continue
        if sim.current.opname == "SWAP" and sim.current.arg == 2 and len(sim.stack) >= 2:
            following = sim.peek(1)
            if following is not None and following.opname == "LOAD_CONST" and following.argval is None:
                sim.stack[-1], sim.stack[-2] = sim.stack[-2], sim.stack[-1]
                sim.index += 1
                continue
        break
    if (
        sim.current is not None
        and sim.current.opname in ("RETURN_VALUE", "RETURN_CONST")
        and not (statements and statements[-1].kind == "return")
    ):
        capture: list[Statement] = []
        sim.outputs.append(capture)
        try:
            sim.step()
        finally:
            sim.outputs.pop()
        statements.extend(capture)
        sim.terminated = True
    _clean_stack(sim, base_depth)
    header_items = ", ".join(
        manager.render() if target is None else f"{manager.render()} as {target}"
        for manager, target in items
    )
    sim.emit("with", _block_text([(f"with {header_items}:", statements)]), instruction)
    region_end = sim.region_end
    if region_end is not None and sim.current is not None and sim.current.offset >= region_end:
        sim.terminated = True
        sim.jump_exit = region_end


def _scan_with_item(sim: _Simulator) -> bool:
    depth = 0
    pos = sim.index
    while pos < len(sim.instructions):
        instruction = sim.instructions[pos]
        if instruction.opname == "BEFORE_WITH":
            return depth == 1
        if instruction.opname in _SEGMENT_DISQUALIFIERS or instruction.opname in _CONDITIONAL_JUMPS:
            return False
        try:
            depth += dis.stack_effect(instruction.opcode, instruction.arg)
        except (ValueError, IndexError):
            return False
        if depth < 0:
            return False
        pos += 1
    return False


# try/except/else/finally, from the exception table. The entry that
# starts at the current instruction points at the handler block;
# the normal path (body, then else/finally/continuation) is laid out
# before the handler, and handler bodies jump back to the merge
# point or duplicate the continuation.


def _try_entry_at(sim: _Simulator, instruction):
    for entry in sim.exception_entries:
        if entry.start != instruction.offset or id(entry) in sim.consumed_entries:
            continue
        if entry.target not in sim.offset_index:
            continue
        handler = sim.instructions[sim.offset_index[entry.target]]
        if handler.opname != "PUSH_EXC_INFO":
            continue
        following_index = sim.offset_index[entry.target] + 1
        following = sim.instructions[following_index] if following_index < len(sim.instructions) else None
        if following is not None and following.opname == "WITH_EXCEPT_START":
            continue
        return entry
    return None


def _handler_kind(sim: _Simulator, entry: _ExceptionEntry) -> str:
    """'except' if the handler checks exception types, else 'finally'."""
    pos = sim.offset_index[entry.target] + 1
    # Bare except: POP_TOP of the exception, then the body.
    # Typed except: type expression, CHECK_EXC_MATCH, jump.
    # Finally: the finally body, then RERAISE.
    depth = 0
    while pos < len(sim.instructions):
        instruction = sim.instructions[pos]
        if instruction.opname == "CHECK_EXC_MATCH":
            return "except"
        if instruction.opname == "RERAISE":
            return "finally"
        if instruction.opname == "POP_TOP" and depth == 0:
            return "except"
        if instruction.opname in ("POP_EXCEPT", "PUSH_EXC_INFO"):
            return "finally"
        try:
            depth += dis.stack_effect(instruction.opcode, instruction.arg)
        except (ValueError, IndexError):
            return "finally"
        pos += 1
    return "finally"


def _parse_try(sim: _Simulator, instruction) -> None:
    sim.flush_pending()
    entry = _try_entry_at(sim, instruction)
    base_depth = len(sim.stack)
    region_end = sim.region_end
    sim.consumed_entries.add(id(entry))
    # Body: up to the protected region end, plus trailing completion
    # instructions (store/pop/return) that cannot raise and are
    # therefore outside the protected range.
    body = sim.process_region(entry.end)
    statements = list(body.statements)
    while (
        not body.terminated
        and sim.current is not None
        and (region_end is None or sim.current.offset < region_end)
        and sim.current.offset < entry.target
        and sim.current.opname in _STORE_OPS | {"POP_TOP", "RETURN_VALUE", "RETURN_CONST"}
        and len(sim.stack) > base_depth
    ):
        capture: list[Statement] = []
        sim.outputs.append(capture)
        try:
            sim.step()
            sim.flush_pending()
        finally:
            sim.outputs.pop()
        statements.extend(capture)
        if sim.terminated:
            body = _RegionResult(statements, True, sim.jump_exit)
            sim.terminated = False
            break
    normal_start = sim.current.offset if sim.current else entry.target
    pending_return = False
    if len(sim.stack) > base_depth and sim.stack[-1].kind not in ("iterator", "with_exit", "exception", "null"):
        # A return value waiting below the inline finally block.
        value = sim.pop()
        statements.append(
            Statement("return", f"return {value.render()}", instruction.starts_line, instruction.offset)
        )
        sim.stack.append(Expr("const", None))
        pending_return = True
    kind = _handler_kind(sim, entry)
    if kind == "finally":
        finally_statements, _ = _parse_finally_handler(sim, entry, base_depth)
        normal = _capture_normal_path(sim, normal_start, entry, region_end, base_depth)
        if pending_return and normal and normal[-1].kind == "return":
            normal = normal[:-1]
        else_statements, continuation = _split_finally(normal, finally_statements)
        parts = [("try:", statements)]
        if else_statements:
            parts.append(("else:", else_statements))
        parts.append(("finally:", finally_statements))
        sim.emit("try", _block_text(parts), instruction)
        _emit_continuation(sim, continuation, region_end)
        return
    handlers, merge_offset, duplicated, handler_terminates, handler_end = _parse_except_handlers(sim, entry, base_depth)
    # An outer try whose body is exactly this try has no entry
    # covering the body; its handler is reached from this try's
    # handler cleanup entries.
    outer_handlers = None
    for candidate in sim.exception_entries:
        if id(candidate) in sim.consumed_entries:
            continue
        if not (entry.target <= candidate.start <= handler_end):
            continue
        if candidate.target <= entry.target or candidate.target not in sim.offset_index:
            continue
        handler = sim.instructions[sim.offset_index[candidate.target]]
        if handler.opname == "PUSH_EXC_INFO" and _handler_kind(sim, candidate) == "except":
            for other in sim.exception_entries:
                if other.target == candidate.target:
                    sim.consumed_entries.add(id(other))
            outer_handlers, _m, _d, _t, _e = _parse_except_handlers(sim, candidate, base_depth)
            break
    # A finally clause wraps the except handlers in its own entry.
    finally_statements = None
    for candidate in sim.exception_entries:
        if id(candidate) in sim.consumed_entries:
            continue
        if candidate.start > entry.target and candidate.target in sim.offset_index:
            handler = sim.instructions[sim.offset_index[candidate.target]]
            if handler.opname == "PUSH_EXC_INFO" and _handler_kind(sim, candidate) == "finally":
                # Only the entry whose protected range covers the
                # handler/else path belongs to this try.
                if candidate.start <= entry.target + 64:
                    # Every entry pointing at this finally handler
                    # (else path, handler cleanup) belongs to it.
                    for other in sim.exception_entries:
                        if other.target == candidate.target:
                            sim.consumed_entries.add(id(other))
                    finally_statements, _ = _parse_finally_handler(sim, candidate, base_depth)
                    break
    if handler_terminates and finally_statements is None and duplicated is None and merge_offset is None:
        # The handler always leaves the construct, so the normal
        # path after the body is the continuation, not an else.
        end = region_end if region_end is not None else entry.target
        _set_index(sim, normal_start)
        normal = sim.process_region(end).statements if normal_start < end else []
        _clean_stack(sim, base_depth)
        if normal and normal[-1].kind == "continue":
            normal = normal[:-1]
        parts = [("try:", statements)]
        for header, handler_body in handlers:
            parts.append((header, handler_body))
        _emit_try(sim, instruction, parts, outer_handlers)
        _emit_continuation(sim, normal, region_end)
        return
    normal = _capture_normal_path(
        sim, normal_start, entry, region_end, base_depth, None if finally_statements is not None else merge_offset
    )
    if pending_return and normal and normal[-1].kind == "return":
        normal = normal[:-1]
    if finally_statements is not None:
        else_statements, continuation = _split_finally(normal, finally_statements)
    elif duplicated is not None:
        if duplicated and len(normal) >= len(duplicated) and [s.text for s in normal[-len(duplicated) :]] == [
            s.text for s in duplicated
        ]:
            else_statements = normal[: -len(duplicated)] if duplicated else normal
            continuation = duplicated
        else:
            else_statements = []
            continuation = normal
    else:
        else_statements = normal
        continuation = []
    parts = [("try:", statements)]
    for header, handler_body in handlers:
        parts.append((header, handler_body))
    if else_statements:
        parts.append(("else:", else_statements))
    if finally_statements is not None:
        parts.append(("finally:", finally_statements))
    _emit_try(sim, instruction, parts, outer_handlers)
    if merge_offset is not None and finally_statements is None and duplicated is None:
        _set_index(sim, merge_offset)
        if region_end is not None and merge_offset >= region_end:
            sim.terminated = True
            sim.jump_exit = merge_offset
    else:
        _emit_continuation(sim, continuation, region_end)


def _emit_try(sim, instruction, parts, outer_handlers) -> None:
    if outer_handlers:
        inner = Statement("try", _block_text(parts), instruction.starts_line, instruction.offset)
        outer_parts = [("try:", [inner])]
        for header, handler_body in outer_handlers:
            outer_parts.append((header, handler_body))
        sim.emit("try", _block_text(outer_parts), instruction)
    else:
        sim.emit("try", _block_text(parts), instruction)


def _capture_normal_path(sim, normal_start, entry, region_end, base_depth, merge_offset=None):
    """Statements on the normal path after the try body."""
    if merge_offset is not None:
        end = merge_offset
    else:
        end = entry.target
        if region_end is not None:
            end = min(end, region_end)
    if normal_start >= end:
        return []
    _set_index(sim, normal_start)
    captured = sim.process_region(end).statements
    _clean_stack(sim, base_depth)
    return captured


def _split_finally(normal, finally_statements):
    """Split normal path into (else, continuation) around finally."""
    texts = [s.text for s in normal]
    finally_texts = [s.text for s in finally_statements]
    if finally_texts:
        for pos in range(len(texts) - len(finally_texts) + 1):
            if texts[pos : pos + len(finally_texts)] == finally_texts:
                return normal[:pos], normal[pos + len(finally_texts) :]
    return [], normal


def _emit_continuation(sim, continuation, region_end) -> None:
    for statement in continuation:
        sim.statements.append(statement)
    if region_end is not None:
        _set_index(sim, region_end)
        sim.terminated = True
        sim.jump_exit = region_end
    else:
        # The normal path already captured everything after the
        # construct; what remains is handler/cleanup blocks.
        sim.terminated = True
        sim.index = len(sim.instructions)


def _parse_finally_handler(sim, entry, base_depth):
    """Parse a finally handler block; return (statements, end)."""
    saved_index = sim.index
    saved_stack = list(sim.stack)
    _set_index(sim, entry.target)
    sim.index += 1  # PUSH_EXC_INFO
    sim.stack = saved_stack[:base_depth] + [Expr("exception")]
    body = sim.process_region(None, stop_ops=frozenset({"RERAISE"}))
    _clean_stack(sim, base_depth)
    sim.index = saved_index
    sim.stack = saved_stack
    return body.statements, None


def _cleanup_offset(sim: _Simulator, start_offset: int) -> int | None:
    """Offset of the COPY/POP_EXCEPT/RERAISE cleanup block, if any."""
    for pos, instruction in enumerate(sim.instructions):
        if instruction.offset < start_offset:
            continue
        if instruction.opname == "COPY" and instruction.arg == 3:
            following = sim.instructions[pos + 1] if pos + 1 < len(sim.instructions) else None
            if following is not None and following.opname == "POP_EXCEPT":
                return instruction.offset
    return None


def _parse_except_handlers(sim, entry, base_depth):
    """Parse except handler blocks.

    Returns (handlers, merge_offset, duplicated_continuation).
    """
    saved_index = sim.index
    saved_stack = list(sim.stack)
    handlers: list[tuple[str, list[Statement]]] = []
    merge_offset = None
    duplicated = None
    handler_end = entry.target
    _set_index(sim, entry.target)
    sim.index += 1  # PUSH_EXC_INFO
    sim.stack = saved_stack[:base_depth] + [Expr("exception")]
    while True:
        current = sim.current
        if current is None or current.opname == "RERAISE":
            break
        if current.opname == "POP_TOP":
            # Bare except.
            sim.stack.pop()
            sim.index += 1
            header = "except:"
            next_handler = None
        else:
            # Type expression, then CHECK_EXC_MATCH and a jump to
            # the next handler segment.
            while sim.current is not None and sim.current.opname != "CHECK_EXC_MATCH":
                sim.step()
            if sim.current is None:
                break
            type_expr = sim.pop()
            sim.index += 1  # CHECK_EXC_MATCH
            jump = sim.current
            if jump is None or jump.opname != "POP_JUMP_IF_FALSE":
                raise _Barrier(jump or current, "except handler without a match jump")
            next_handler = jump.argval
            sim.index += 1
            target_name = None
            current = sim.current
            if current is not None and current.opname in _STORE_OPS:
                target_name = str(current.argval)
                sim.stack.pop()  # the exception
                sim.index += 1
            elif current is not None and current.opname == "POP_TOP":
                sim.stack.pop()
                sim.index += 1
            header = f"except {type_expr.render()}"
            if target_name:
                header += f" as {target_name}"
            header += ":"
        body = sim.process_region(None, stop_ops=frozenset({"POP_EXCEPT"}))
        handler_body = list(body.statements)
        if sim.current is not None and sim.current.opname == "POP_EXCEPT":
            sim.index += 1
        # Cleanup of an `as` target: None store plus delete.
        cleanup = [sim.peek(ahead) for ahead in range(3)]
        if (
            len(cleanup) == 3
            and cleanup[0] is not None
            and cleanup[0].opname == "LOAD_CONST"
            and cleanup[0].argval is None
            and cleanup[1] is not None
            and cleanup[1].opname in _STORE_OPS
            and cleanup[2] is not None
            and cleanup[2].opname.startswith("DELETE_")
        ):
            sim.index += 3
        following = sim.current
        if following is not None and following.opname == "POP_TOP" and sim.loops:
            # Break from a for loop: pop the iterator, then jump to
            # the merge point or duplicate the continuation.
            capture: list[Statement] = []
            sim.outputs.append(capture)
            try:
                sim.step()
            finally:
                sim.outputs.pop()
            handler_body.extend(capture)
            sim.terminated = False
        elif following is not None and following.opname == "NOP" and sim.loops and sim.loops[-1].kind == "while":
            sim.index += 1
            capture = []
            sim.outputs.append(capture)
            try:
                _emit_break(sim, following)
            finally:
                sim.outputs.pop()
            handler_body.extend(capture)
            sim.terminated = False
        elif following is not None and following.opname in ("JUMP_BACKWARD", "JUMP_FORWARD"):
            target = following.argval
            if sim.loops and target in sim.loops[-1].continue_targets:
                handler_body.append(Statement("continue", "continue", following.starts_line, following.offset))
            elif sim.loops and target >= sim.loops[-1].exit_offset:
                handler_body.append(Statement("break", "break", following.starts_line, following.offset))
                sim.loops[-1].break_target = target
            elif target < entry.target:
                merge_offset = target
            sim.index += 1
        elif following is not None and following.opname in ("RETURN_VALUE", "RETURN_CONST"):
            capture: list[Statement] = []
            sim.outputs.append(capture)
            try:
                sim.step()
            finally:
                sim.outputs.pop()
            handler_body.extend(capture)
            sim.terminated = False
        elif following is not None and (next_handler is None or following.offset < next_handler):
            # Duplicated continuation (or finally inline) up to the
            # next handler segment, or to the cleanup block after a
            # bare except handler.
            end = next_handler
            if end is None:
                end = _cleanup_offset(sim, following.offset)
            is_break = (
                sim.loops
                and sim.loops[-1].kind == "while"
                and end is not None
                and _matches_after_loop(sim, following.offset, end, sim.loops[-1].exit_offset)
            )
            captured = sim.process_region(end).statements
            _clean_stack(sim, base_depth)
            if is_break:
                handler_body.append(
                    Statement("break", "break", following.starts_line, following.offset)
                )
                sim.loops[-1].break_continuation = captured
            elif duplicated is None:
                duplicated = captured
        handlers.append((header, handler_body))
        if sim.current is not None:
            handler_end = max(handler_end, sim.current.offset)
        if next_handler is None:
            break
        _set_index(sim, next_handler)
        sim.stack = saved_stack[:base_depth] + [Expr("exception")]
    sim.index = saved_index
    sim.stack = saved_stack
    sim.terminated = False
    handler_terminates = any(
        body and _is_terminator(body[-1]) for _header, body in handlers
    )
    return handlers, merge_offset, duplicated, handler_terminates, handler_end


# -- definitions and comprehensions (phase 4) ------------------------
# A MAKE_FUNCTION value stored under a name is a def statement, the
# __build_class__ call is a class statement, and decorator calls wrap
# either. Bodies are reconstructed recursively and spliced in.
# Comprehensions are inlined by CPython 3.12: the outermost iterable
# is evaluated, the target variables are saved with
# LOAD_FAST_AND_CLEAR, an empty collection is built, and the clauses
# run as ordinary loops appending to that collection. A generator
# expression keeps its own code object and is folded back from its
# for/if/yield nesting.


def _definition_inner(expr: Expr) -> Expr:
    return expr.children[0] if expr.kind == "decorated" else expr


def _propagate_unsupported(sim: _Simulator, body: Reconstruction, qualname: str) -> None:
    for item in body.unsupported:
        sim.unsupported.append(
            Unsupported(item.offset, item.opname, f"in {qualname}: {item.reason}")
        )


def _body_statements(sim: _Simulator, code: types.CodeType, *, is_class: bool) -> list[Statement]:
    body = reconstruct(code)
    _propagate_unsupported(sim, body, code.co_qualname)
    statements = list(body.statements)
    if is_class:
        # The class body prologue binds __module__ and __qualname__;
        # a __classcell__ return at the end feeds zero-argument super.
        if statements and statements[0].text == "__module__ = __name__":
            statements.pop(0)
        if statements and statements[0].text.startswith("__qualname__ = "):
            statements.pop(0)
        if statements and statements[-1].text in ("return __classcell__", "return __class__"):
            statements.pop()
        if statements and statements[-1].text == "__classcell__ = __class__":
            statements.pop()
    else:
        if code.co_consts and isinstance(code.co_consts[0], str):
            statements.insert(0, Statement("docstring", repr(code.co_consts[0]), code.co_firstlineno, 0))
        # A global/nonlocal declaration leaves no instruction of its
        # own; it is recovered from the stores that require it and
        # written at the top of the body. A declaration for a name
        # only read cannot be recovered and is not needed.
        globals_: list[str] = []
        nonlocals: list[str] = []
        for instruction in dis.get_instructions(code):
            if instruction.opname in ("STORE_GLOBAL", "DELETE_GLOBAL"):
                if instruction.argval not in globals_:
                    globals_.append(instruction.argval)
            elif instruction.opname in ("STORE_DEREF", "DELETE_DEREF"):
                if instruction.argval in code.co_freevars and instruction.argval not in nonlocals:
                    nonlocals.append(instruction.argval)
        insert_at = 1 if statements and statements[0].kind == "docstring" else 0
        declarations = []
        if globals_:
            declarations.append(Statement("global", f"global {', '.join(globals_)}", code.co_firstlineno, 0))
        if nonlocals:
            declarations.append(
                Statement("nonlocal", f"nonlocal {', '.join(nonlocals)}", code.co_firstlineno, 0)
            )
        statements[insert_at:insert_at] = declarations
    if body.unsupported and not statements:
        statements.append(Statement("pass", "pass", code.co_firstlineno, 0))
    for item in body.unsupported:
        statements.append(
            Statement("comment", f"# unsupported: {item.opname} at offset {item.offset}: {item.reason}", None, item.offset)
        )
    return statements


def _definition_text(sim: _Simulator, expr: Expr, target: str) -> str:
    inner = _definition_inner(expr)
    lines: list[str] = []
    if expr.kind == "decorated":
        lines.extend(f"@{decorator.render()}" for decorator in expr.extra["decorators"])
    if inner.kind == "class":
        parts = [base.render() for base in inner.extra["bases"]]
        for keyword, value in inner.extra["keywords"]:
            parts.append(f"**{value.render()}" if keyword is None else f"{keyword}={value.render()}")
        header = f"class {target}({', '.join(parts)}):" if parts else f"class {target}:"
        body = _body_statements(sim, inner.extra["code"], is_class=True)
    else:
        code = inner.extra["code"]
        prefix = "async def" if code.co_flags & 0x280 else "def"
        header = f"{prefix} {target}({_render_parameters(code, inner.extra)})"
        annotations = inner.extra.get("annotations", {})
        if "return" in annotations:
            header += f" -> {annotations['return'].render()}"
        header += ":"
        body = _body_statements(sim, code, is_class=False)
    lines.append(header)
    lines.extend(_indent_lines(body))
    return "\n".join(lines)


def _genexpr_comprehension(sim: _Simulator, function: Expr, iterable: Expr, instruction) -> Expr:
    """Fold a <genexpr> code object's for/if/yield nesting into clauses."""
    code = function.extra["code"]
    instructions = list(dis.get_instructions(code))
    for_iter = next((pos for pos, ins in enumerate(instructions) if ins.opname == "FOR_ITER"), None)
    if for_iter is None or for_iter == 0 or instructions[for_iter - 1].opname != "LOAD_FAST":
        sim.unsupported.append(
            Unsupported(instruction.offset, instruction.opname, "generator expression form is not reconstructed yet")
        )
        return Expr(
            "comprehension",
            "genexpr",
            children=(Expr("name", "<unsupported>"),),
            extra=(("for", "x", iterable, False),),
        )
    child = _Simulator(code=code, instructions=instructions)
    child.stack = [Expr("iterator", children=(iterable,))]
    child.index = for_iter
    body = child.run()
    _propagate_unsupported(sim, body, code.co_qualname)
    try:
        nodes = ast.parse("\n".join(statement.text for statement in body.statements)).body
    except SyntaxError:
        nodes = []
    clauses: list[tuple] = []

    def walk(nodes: list, first: bool) -> str | None:
        for node in nodes:
            if isinstance(node, ast.For) and not node.orelse:
                clause_iterable = iterable if first else Expr("name", ast.unparse(node.iter))
                clauses.append(("for", ast.unparse(node.target), clause_iterable, False))
                return walk(node.body, False)
            if isinstance(node, ast.If) and not node.orelse:
                if len(node.body) == 1 and isinstance(node.body[0], ast.Continue):
                    test = node.test
                    condition = (
                        test.operand
                        if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not)
                        else ast.UnaryOp(op=ast.Not(), operand=test)
                    )
                    clauses.append(("if", Expr("name", ast.unparse(condition))))
                    continue
                clauses.append(("if", Expr("name", ast.unparse(node.test))))
                return walk(node.body, False)
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Yield):
                return ast.unparse(node.value.value) if node.value.value is not None else "None"
            if (
                isinstance(node, ast.Return)
                and isinstance(node.value, ast.Constant)
                and node.value.value is None
            ):
                continue
            return None
        return None

    element = walk(nodes, True)
    if element is None or not clauses:
        sim.unsupported.append(
            Unsupported(instruction.offset, instruction.opname, "generator expression form is not reconstructed yet")
        )
        element = "<unsupported>"
        if not clauses:
            clauses = [("for", "x", iterable, False)]
    return Expr("comprehension", "genexpr", children=(Expr("name", element),), extra=tuple(clauses))


def _comprehension_prologue(sim: _Simulator):
    """Saved names and build op if the GET_ITER starts a comprehension."""
    pos = sim.index + 1
    saved: list[str] = []
    while pos < len(sim.instructions) and sim.instructions[pos].opname in (
        "LOAD_FAST_AND_CLEAR",
        "MAKE_CELL",
    ):
        if sim.instructions[pos].opname == "LOAD_FAST_AND_CLEAR":
            saved.append(sim.instructions[pos].argval)
        pos += 1
    if not saved or pos + 3 >= len(sim.instructions):
        return None
    swap, build, swap2, for_iter = (sim.instructions[pos + ahead] for ahead in range(4))
    if swap.opname != "SWAP" or swap.arg != len(saved) + 1:
        return None
    if build.opname not in ("BUILD_LIST", "BUILD_SET", "BUILD_MAP") or build.arg != 0:
        return None
    if swap2.opname != "SWAP" or swap2.arg != 2 or for_iter.opname != "FOR_ITER":
        return None
    kind = {"BUILD_LIST": "list", "BUILD_SET": "set", "BUILD_MAP": "dict"}[build.opname]
    return saved, kind, pos


def _apply_swap(sim: _Simulator, arg: int) -> None:
    sim.stack[-1], sim.stack[-arg] = sim.stack[-arg], sim.stack[-1]


def _parse_comp_condition(sim: _Simulator, active: list[int], clause_end: int) -> Expr | None:
    """Parse an if clause at a conditional jump, or return None.

    A comprehension condition jumps to the clause body and falls
    through to a backward jump to the clause FOR_ITER. A conditional
    expression in the element does not have that shape and is left
    for the ordinary expression parser.
    """
    jumps = [sim.current]
    pos = sim.index + 1
    while True:
        following = sim.instructions[pos] if pos < len(sim.instructions) else None
        if (
            following is not None
            and following.opname in ("JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT")
            and following.argval in active
        ):
            break
        segment_jump = _scan_condition_segment(sim, pos)
        if segment_jump is None:
            return None
        candidate = sim.instructions[segment_jump]
        if candidate.offset >= clause_end:
            return None
        segment = sim.instructions[pos : segment_jump + 1]
        if any(
            ins.opname in ("END_FOR", "RETURN_VALUE", "RETURN_CONST")
            or (ins.opname in ("LIST_APPEND", "SET_ADD", "MAP_ADD") and ins.arg >= 2)
            for ins in segment
        ):
            return None
        jumps.append(candidate)
        pos = segment_jump + 1
        if len(jumps) > 16:
            return None
    skip = sim.instructions[pos]
    body_offset = sim.instructions[pos + 1].offset if pos + 1 < len(sim.instructions) else None
    if jumps[-1].argval != body_offset:
        return None

    def combine(index: int, built: list[Expr]) -> Expr | None:
        jump = jumps[index]
        sense, expr = _jump_sense(jump, built[index])
        if index == len(jumps) - 1:
            return expr if sense else _negate(expr)
        rest = combine(index + 1, built)
        if rest is None:
            return None
        if jump.argval == body_offset:
            return _combine_boolop("or", expr if sense else _negate(expr), rest)
        if jump.argval == skip.offset:
            return _combine_boolop("and", _negate(expr) if sense else expr, rest)
        return None

    placeholders = [Expr("name", "?")] * len(jumps)
    if combine(0, placeholders) is None:
        raise _Barrier(
            jumps[0],
            "compound comprehension condition with an intermediate jump is not reconstructed yet",
        )
    exprs = [sim.pop()]
    sim.index += 1
    for jump in jumps[1:]:
        while sim.current is not None and sim.current.offset < jump.offset:
            sim.step()
            if sim.stopped:
                raise _Barrier(jump, "comprehension condition could not be reconstructed")
        exprs.append(sim.pop())
        sim.index += 1
    sim.index += 1  # the backward jump to FOR_ITER
    return combine(0, exprs)


def _parse_comprehension(sim: _Simulator, instruction, prologue) -> None:
    saved, kind, swap_pos = prologue
    sim.flush_pending()
    iterable = sim.pop()
    # Replay the prologue on the simulated stack so the saved
    # variables, the collection and the iterator sit exactly where
    # the compiler put them; the restore sequence is then checked
    # against that arrangement.
    sim.stack.append(Expr("iterator", children=(iterable,)))
    for name in saved:
        sim.stack.append(Expr("saved", name))
    sim.index = swap_pos
    _apply_swap(sim, sim.current.arg)
    sim.index += 2  # SWAP and BUILD_*
    sim.stack.append(Expr("collection", kind))
    _apply_swap(sim, 2)
    sim.index += 1  # SWAP 2; current is FOR_ITER
    clause_end = sim.current.argval
    clauses: list[tuple] = []
    active: list[int] = []
    element: Expr | None = None
    append_ops = {"list": "LIST_APPEND", "set": "SET_ADD", "dict": "MAP_ADD"}[kind]
    while element is None:
        for_instruction = sim.current
        if for_instruction is None or for_instruction.opname != "FOR_ITER":
            raise _Barrier(instruction, "comprehension clause does not start with FOR_ITER")
        active.append(for_instruction.offset)
        sim.index += 1
        target = _parse_for_target(sim, for_instruction)
        clauses.append(("for", target, iterable, False))
        # Clause body: if clauses, a nested for clause, or the
        # element. Each is an expression segment; the terminator
        # tells them apart.
        while element is None:
            base_depth = len(sim.stack)
            statements_before = len(sim.statements)
            while True:
                current = sim.current
                if current is None:
                    raise _Barrier(instruction, "comprehension runs past the code object")
                depth = len(sim.stack) - base_depth
                if current.opname == append_ops and current.arg >= 2:
                    if depth != (2 if kind == "dict" else 1):
                        raise _Barrier(current, "comprehension element left an unexpected stack")
                    if kind == "dict":
                        value, key = sim.pop(), sim.pop()
                        element = Expr("dict_element", children=(key, value))
                    else:
                        element = sim.pop()
                    sim.index += 1
                    break
                if current.opname == "GET_ITER" and depth == 1:
                    following = sim.peek(1)
                    if following is not None and following.opname == "FOR_ITER":
                        iterable = sim.pop()
                        sim.stack.append(Expr("iterator", children=(iterable,)))
                        sim.index += 1
                        break
                if current.opname in _CONDITIONAL_JUMPS and depth == 1:
                    condition = _parse_comp_condition(sim, active, clause_end)
                    if condition is not None:
                        clauses.append(("if", condition))
                        break
                if current.opname in ("END_FOR", "JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT") and depth == 0:
                    raise _Barrier(current, "comprehension clause body has an unexpected shape")
                sim.step()
                if sim.stopped:
                    raise _Barrier(instruction, "comprehension body could not be reconstructed")
                if len(sim.statements) != statements_before:
                    del sim.statements[statements_before:]
                    raise _Barrier(current, "comprehension body emitted a statement")
            if element is not None:
                break
            if sim.current is not None and sim.current.opname == "FOR_ITER":
                break  # nested for clause; the outer loop parses it
            # Otherwise an if clause was consumed; keep scanning the
            # same clause body for the next clause or the element.
    # Element built: jump back to the innermost FOR_ITER, then an
    # END_FOR per clause, innermost first.
    current = sim.current
    if (
        current is None
        or current.opname not in ("JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT")
        or current.argval != active[-1]
    ):
        raise _Barrier(instruction, "comprehension element is not followed by its loop jump")
    sim.index += 1
    for position, for_offset in enumerate(reversed(active)):
        current = sim.current
        if current is None or current.opname != "END_FOR":
            raise _Barrier(instruction, "comprehension clause is not closed by END_FOR")
        sim.index += 1
        if not sim.stack or sim.stack[-1].kind != "iterator":
            raise _Barrier(instruction, "comprehension iterator is not on the stack")
        sim.stack.pop()
        if position < len(active) - 1:
            current = sim.current
            if (
                current is None
                or current.opname not in ("JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT")
                or current.argval != active[-2 - position]
            ):
                raise _Barrier(instruction, "comprehension clauses are not closed in order")
            sim.index += 1
    if kind == "dict":
        result = Expr("comprehension", kind, children=element.children, extra=tuple(clauses))
    else:
        result = Expr("comprehension", kind, children=(element,), extra=tuple(clauses))
    for pos in range(len(sim.stack) - 1, -1, -1):
        if sim.stack[pos].kind == "collection":
            sim.stack[pos] = result
            break
    else:
        raise _Barrier(instruction, "comprehension collection is not on the stack")
    # Restore the saved variables. Either a SWAP brings the result
    # below them and they are stored off the top, or the result is
    # stored immediately to a local and the restores follow it.
    current = sim.current
    if current is not None and current.opname == "SWAP" and current.arg == len(saved) + 1:
        _apply_swap(sim, current.arg)
        sim.index += 1
        for _ in saved:
            current = sim.current
            if (
                current is None
                or current.opname != "STORE_FAST"
                or not sim.stack
                or sim.stack[-1].kind != "saved"
                or sim.stack[-1].value != current.argval
            ):
                raise _Barrier(instruction, "comprehension variable restore has an unexpected shape")
            sim.stack.pop()
            sim.index += 1
        return
    if current is not None and current.opname == "STORE_FAST":
        below = sim.stack[-1 - len(saved) : -1] if saved else []
        restores = [sim.peek(ahead) for ahead in range(1, len(saved) + 1)]
        if len(below) == len(saved) and all(
            restore is not None
            and restore.opname == "STORE_FAST"
            and placeholder.kind == "saved"
            and placeholder.value == restore.argval
            for restore, placeholder in zip(restores, reversed(below))
        ):
            for restore in restores:
                sim.noop_offsets.add(restore.offset)
            del sim.stack[-1 - len(saved) : -1]
            return
    raise _Barrier(instruction, "comprehension variable restore has an unexpected shape")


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
    "LOAD_FAST_AND_CLEAR": _load_name,
    "LOAD_SUPER_ATTR": _load_super_attr,
    "LOAD_LOCALS": _load_locals,
    "LOAD_FROM_DICT_OR_DEREF": _load_from_dict,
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
    "NOP": _nop,
    "POP_JUMP_IF_FALSE": _conditional_jump,
    "POP_JUMP_IF_TRUE": _conditional_jump,
    "POP_JUMP_IF_NONE": _conditional_jump,
    "POP_JUMP_IF_NOT_NONE": _conditional_jump,
    "JUMP_FORWARD": _jump_forward,
    "JUMP_BACKWARD": _jump_backward,
    "JUMP_BACKWARD_NO_INTERRUPT": _jump_backward,
    "GET_ITER": _get_iter,
    "FOR_ITER": _for_iter,
    "END_FOR": _end_for,
    "BEFORE_WITH": _before_with,
}


def reconstruct(code: types.CodeType) -> Reconstruction:
    """Reconstruct the statements of one code object."""
    instructions = list(dis.get_instructions(code))
    return _Simulator(code=code, instructions=instructions).run()
