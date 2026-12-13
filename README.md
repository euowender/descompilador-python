# descompilador-python

A Python bytecode decompiler built in phases, in pure standard library
Python. The goal is to recover readable source code from compiled
`.pyc` files, with an honest measurement of how much of a real program
is actually recovered instead of a demo that only works on toy inputs.

## Status

Phase 1 of 6 is implemented: the foundation every later phase consumes.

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

Nothing here recovers source code yet. That is deliberate: the phases
below build on this layer, and each one ships only when its tests pass.

## Roadmap

1. `.pyc` reader and disassembler with tests and CI. **Done.**
2. Expression reconstruction from the operand stack.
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
PYTHONPATH=src python -m descompilador module.py
```

Example output:

```text
sample.pyc: .pyc, timestamp-based, magic cb0d0d0a
code object <module> (file sample.py, line 1, 9 instructions, 1 blocks)
     0     0  RESUME
     2     1  LOAD_CONST                   1
     4        STORE_NAME                   x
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
back-edges), nested code objects and every CLI mode and error path.

## Requirements

Python 3.12, standard library only. Bytecode produced by other
versions is rejected by design; supporting several versions means a
per-version opcode table, which is future work, not a silent fallback.
