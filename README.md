# descompilador-python

A Python bytecode decompiler built in phases, in pure standard library
Python. The goal is to recover readable source code from compiled
`.pyc` files, with an honest measurement of how much of a real program
is actually recovered instead of a demo that only works on toy inputs.

## Status

Phases 1 and 2 of 6 are implemented.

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

What is not recovered yet is reported, never guessed. Control flow
(`if`, loops, `try`, conditional expressions, comprehensions) stops
reconstruction at the barrier instruction with the statements before
it kept; that is phase 3. Function and class bodies appear as
`<function name>` placeholders; that is phase 4.

## Roadmap

1. `.pyc` reader and disassembler with tests and CI. **Done.**
2. Expression reconstruction from the operand stack. **Done.**
3. Control-flow reconstruction (`if`, `while`, `for`, `try`).
4. Functions, classes and comprehensions.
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

`--source` prints the reconstructed statements; nested code objects
follow under a comment header until phase 4 splices bodies into the
enclosing source. The JSON report carries the same reconstruction
under `code.expressions`, with a `complete` flag and the list of
unsupported instructions when a barrier stopped the recovery.

Example, from a module with `total = price * quantity` and a function
whose body uses a loop:

```text
total = price * quantity
summarize = <function summarize>
# unsupported: MAKE_FUNCTION at offset 14: body of summarize lands in phase 4
# code object summarize
result = 0
# unsupported: GET_ITER at offset 8: control flow and statement forms land in phase 3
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
comparisons, calls, collections, f-strings, imports, tuple swaps,
await/yield-from, and the barrier behaviour at control flow.

## Requirements

Python 3.12, standard library only. Bytecode produced by other
versions is rejected by design; supporting several versions means a
per-version opcode table, which is future work, not a silent fallback.
