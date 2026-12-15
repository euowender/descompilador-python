# descompilador-python

A Python bytecode decompiler built in phases, in pure standard library
Python. The goal is to recover readable source code from compiled
`.pyc` files, with an honest measurement of how much of a real program
is actually recovered instead of a demo that only works on toy inputs.

## Status

Phases 1, 2, 3 and 4 of 6 are implemented.

Phase 1, the foundation every later phase consumes:

- `.pyc` reader with full header validation (PEP 552): magic number,
  timestamp-based and hash-based invalidation flags, source mtime,
  source size and source hash. A file compiled by another CPython
  version is refused with both magic values named, because bytecode is
  not portable across releases and guessing would produce plausible but
  wrong output.
- Instruction decoder with operands resolved against the code object
  tables (constants, names, locals, comparisons), jump targets as
  offsets, a coarse category per opcode and net stack effect.
- Basic blocks and control-flow edges that distinguish fallthrough
  from taken jumps, including backward edges for loops.
- Recursive analysis of nested code objects (functions, classes,
  comprehensions) with a structured report, an opcode histogram and a
  text disassembly.
- Command line interface for `.pyc` and `.py` inputs, with JSON output.

Phase 2, expression reconstruction from the operand stack:

- A stack simulator walks one code object holding expression trees
  instead of values. Loads push leaves, operators combine them, and
  stores become statements: assignments (including chained, tuple,
  unpacking with a starred target, annotated and augmented),
  expression statements, `return`, `del`, `raise` and imports.
- Rendering follows Python operator precedence and associativity, so
  parentheses appear exactly where removing them would change the
  meaning: `(a + b) * c`, `a - (b - c)`, `-a ** 2`, `not (a and b)`.
  The test suite parses the rendered output back and compares ASTs.
- Short-circuit operators are reconstructed from their compiler
  patterns: `and`/`or` from `COPY` plus a conditional jump, and
  chained comparisons such as `a < b <= c` from the
  `SWAP`/`COPY`/`COMPARE_OP` sequence, including the duplicated
  continuation block the compiler emits for the false path.
- Calls with positional, keyword, `*args` and `**kwargs` arguments,
  method calls, attribute and subscript access with slices,
  list/tuple/set/dict displays with unpacking, f-strings with
  conversions and format specs, walrus assignments, `await` and
  `yield from` send loops.

Phase 3, control-flow reconstruction:

- `if`/`elif`/`else` from conditional jumps, including compound
  conditions (`and`, `or`, `not`, `is None`, chained comparisons,
  walrus) rebuilt from the jump chain the compiler emits for them.
- `while` and `for` loops with `else`, `break` and `continue`,
  recognised by their backward jumps and, for `for`, the iterator
  protocol (`GET_ITER`/`FOR_ITER`/`END_FOR`).
- `try`/`except`/`else`/`finally` from the exception table
  (`co_exceptiontable`), including bare and typed handlers, `as`
  targets, nested tries and `break`/`continue`/`return` leaving a
  handler or a `finally` block.
- `with` statements (single and multiple items), `assert`, and
  conditional expressions whose branches meet at a merge jump.
- The compiler duplicates short continuations after a branch
  instead of jumping to a merge point. Identical statement suffixes
  on both paths are recognised as that duplicated continuation and
  emitted once, after the construct.

Phase 4, functions, classes and comprehensions:

- A `MAKE_FUNCTION` value stored under a name becomes a `def` or
  `async def` statement with the body spliced in, recursively, so
  nested functions and closures nest to any depth. The signature is
  rebuilt from the code object plus the defaults, keyword defaults
  and annotations pushed before `MAKE_FUNCTION`: positional-only and
  keyword-only parameters, `*args`, `**kwargs`, annotations and the
  return annotation. Docstrings are recovered, and a `global` or
  `nonlocal` declaration is recovered from the stores that require
  it. Decorator calls become decorator lines, and a lambda renders
  inline.
- The `__build_class__` call becomes a `class` statement with bases
  and class keywords (`metaclass=...`), the class body spliced in
  without its `__module__`/`__qualname__` prologue, methods and
  nested classes included, and zero-argument `super()` recovered
  from `LOAD_SUPER_ATTR`.
- List, set and dict comprehensions are inlined by CPython 3.12
  (PEP 709): the saved-variable prologue is recognised, and the
  clauses are rebuilt from the loop bytecode, including multiple
  `for` clauses, `if` clauses with compound conditions, tuple
  targets, walrus targets and nested comprehensions. A generator
  expression keeps its own code object; its `for`/`if`/`yield`
  nesting is folded back into clauses.

Some forms compile to bytecode that does not determine a unique
structured reading, and are normalised to an equivalent form: a loop
`else` without `break` becomes the continuation after the loop, a
conditional expression with a duplicated continuation becomes
`if`/`else`, nested `with` items merge into one statement, a
comprehension `if a and b` becomes `if a if b`, and a `global` or
`nonlocal` declaration for a name that is only read is not written
back. Local variable annotations are erased by the compiler and
cannot be recovered. What is not recovered yet is reported, never
guessed: `match` patterns beyond a simple comparison, async
iteration (including async comprehensions), generic type parameters
(`def f[T](...)`) and compound comprehension conditions whose jumps
land on an intermediate segment stop reconstruction at a barrier
with the statements before it kept.

## Roadmap

1. `.pyc` reader and disassembler with tests and CI. **Done.**
2. Expression reconstruction from the operand stack. **Done.**
3. Control-flow reconstruction (`if`, `while`, `for`, `try`). **Done.**
4. Functions, classes and comprehensions. **Done.**
5. Recovery metric against a corpus of real programs, with an honest
   report of what is not recovered.
6. Side-by-side bytecode and reconstructed-code view.

## Usage

```bash
PYTHONPATH=src python -m descompilador module.pyc
PYTHONPATH=src python -m descompilador module.pyc --json
PYTHONPATH=src python -m descompilador module.pyc --header
PYTHONPATH=src python -m descompilador module.pyc --source
PYTHONPATH=src python -m descompilador module.py --source
```

`--source` prints the reconstructed module with function and class
bodies spliced into the enclosing source. The JSON report carries
the same reconstruction under `code.expressions`, with a `complete`
flag and the list of unsupported instructions when a barrier stopped
the recovery.

Example, from the bundled sample module:

```text
def classify(value):
    if value > 0:
        return 'positive'
    if value < 0:
        return 'negative'
    return 'zero'
def total(values):
    result = 0
    for value in values:
        result += value
    return result
```

## Security note

The payload of a `.pyc` is marshalled data, and `marshal` is not a safe
format for untrusted input. Only open `.pyc` files from sources you
already trust. Header validation rejects foreign bytecode versions, but
it does not make a hostile file safe.

## Tests

```bash
PYTHONPATH=src python -m unittest discover -s tests -v
```

The suite covers header parsing for both invalidation modes, foreign
magic rejection, corrupt and non-code payloads, operand resolution,
jump targets, block splitting, control-flow edges (including loop
back-edges), nested code objects, every CLI mode and error path, and
expression reconstruction: precedence round-trips verified by parsing
the rendered source back to an equal AST, short-circuit and chained
comparisons, calls, collections, f-strings, imports, tuple swaps and
await/yield-from; and control-flow reconstruction: `if`/`elif`/`else`,
compound conditions, `while`/`for` with `else`/`break`/`continue`,
`try`/`except`/`else`/`finally`, `with`, `assert` and conditional
expressions, round-tripped by AST, plus a semantic test that executes
a reconstructed function body against the original; and definitions:
signatures, decorators, classes with `super()`, closures, lambdas,
comprehensions and generator expressions, round-tripped by AST, plus
a semantic test that executes a reconstructed module.

## Requirements

Python 3.12, standard library only. Bytecode produced by other
versions is rejected by design; supporting several versions means a
per-version opcode table, which is future work, not a silent fallback.
