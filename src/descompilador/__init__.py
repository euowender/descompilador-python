"""Python bytecode decompiler, built in phases.

Phase 1 (this release): .pyc reader with header validation, an
instruction decoder with resolved operands, basic blocks with
control-flow edges, a structured report and a CLI. Expression and
control-flow reconstruction land in the following phases; nothing here
claims to recover source code yet.
"""

from .blocks import BasicBlock, Edge, control_flow_edges, split_blocks
from .errors import DecompilerError, InvalidPycError, UnsupportedMagicError
from .header import PycHeader, parse_header
from .instructions import Instruction, categorize, decode
from .reader import PycFile, compile_source, load_pyc, load_pyc_bytes, walk_code_objects
from .report import CodeReport, analyze, render_text

__version__ = "0.1.0"

__all__ = [
    "BasicBlock",
    "CodeReport",
    "DecompilerError",
    "Edge",
    "Instruction",
    "InvalidPycError",
    "PycFile",
    "PycHeader",
    "UnsupportedMagicError",
    "__version__",
    "analyze",
    "categorize",
    "compile_source",
    "control_flow_edges",
    "decode",
    "load_pyc",
    "load_pyc_bytes",
    "parse_header",
    "render_text",
    "split_blocks",
    "walk_code_objects",
]
