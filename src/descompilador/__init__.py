"""Python bytecode decompiler, built in phases.

Phase 1: .pyc reader with header validation, an instruction decoder
with resolved operands, basic blocks with control-flow edges, a
structured report and a CLI. Phase 2 (this release): expression
reconstruction from the operand stack, with precedence-correct
rendering, short-circuit operators and chained comparisons.
Control-flow reconstruction (phase 3) and function/class bodies
(phase 4) are reported as barriers and placeholders, never guessed.
"""

from .blocks import BasicBlock, Edge, control_flow_edges, split_blocks
from .expressions import Expr, Reconstruction, Statement, Unsupported, reconstruct
from .errors import DecompilerError, InvalidPycError, UnsupportedMagicError
from .header import PycHeader, parse_header
from .instructions import Instruction, categorize, decode
from .reader import PycFile, compile_source, load_pyc, load_pyc_bytes, walk_code_objects
from .report import CodeReport, analyze, render_source, render_text

__version__ = "0.2.0"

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
]
