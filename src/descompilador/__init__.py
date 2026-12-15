"""Python bytecode decompiler, built in phases.

Phase 1: .pyc reader with header validation, an instruction decoder
with resolved operands, basic blocks with control-flow edges, a
structured report and a CLI. Phase 2: expression reconstruction from
the operand stack, with precedence-correct rendering, short-circuit
operators and chained comparisons. Phase 3: control-flow
reconstruction (if/elif/else, while/for with else, break and
continue, try/except/else/finally from the exception table, with,
assert, conditional expressions). Phase 4: functions, classes and comprehensions, with bodies spliced
into the enclosing source. Phase 5: an honest recovery metric against
a pinned corpus of real standard library modules. Phase 6 (this
release): a side-by-side bytecode and reconstructed-code view,
generated from real decompiler output. What cannot be recovered is
reported as a barrier, never guessed.
"""

from .blocks import BasicBlock, Edge, control_flow_edges, split_blocks
from .expressions import Expr, Reconstruction, Statement, Unsupported, reconstruct
from .errors import DecompilerError, InvalidPycError, UnsupportedMagicError
from .header import PycHeader, parse_header
from .instructions import Instruction, categorize, decode
from .metric import (
    STDLIB_CORPUS,
    CorpusMetric,
    FileMetric,
    measure_paths,
    measure_source,
    measure_stdlib_corpus,
    render_metric_markdown,
    stdlib_corpus_paths,
)
from .reader import PycFile, compile_source, load_pyc, load_pyc_bytes, walk_code_objects
from .report import CodeReport, analyze, render_source, render_text

__version__ = "1.0.0"

__all__ = [
    "BasicBlock",
    "CodeReport",
    "DecompilerError",
    "Expr",
    "Edge",
    "Instruction",
    "InvalidPycError",
    "PycFile",
    "PycHeader",
    "Reconstruction",
    "UnsupportedMagicError",
    "__version__",
    "Statement",
    "CorpusMetric",
    "Unsupported",
    "analyze",
    "categorize",
    "compile_source",
    "control_flow_edges",
    "decode",
    "load_pyc",
    "load_pyc_bytes",
    "parse_header",
    "reconstruct",
    "render_source",
    "render_text",
    "split_blocks",
    "walk_code_objects",
    "CorpusMetric",
    "FileMetric",
    "STDLIB_CORPUS",
    "measure_paths",
    "measure_source",
    "measure_stdlib_corpus",
    "render_metric_markdown",
    "stdlib_corpus_paths",
]
