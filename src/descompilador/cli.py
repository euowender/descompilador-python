"""Command line interface.

    python -m descompilador module.pyc            disassembly as text
    python -m descompilador module.pyc --json     structured report
    python -m descompilador module.py             compile, then disassemble
    python -m descompilador module.pyc --header   header fields only
    python -m descompilador module.pyc --source   reconstructed expressions
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .errors import DecompilerError
from .header import parse_header
from .reader import compile_source, load_pyc
from .report import analyze, render_source, render_text


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="descompilador",
        description="Read .pyc files and disassemble Python bytecode.",
    )
    parser.add_argument("path", help="a .pyc file, or a .py file to compile first")
    parser.add_argument("--json", action="store_true", help="emit the structured report as JSON")
    parser.add_argument("--header", action="store_true", help="print only the .pyc header fields")
    parser.add_argument("--source", action="store_true", help="print reconstructed expressions as source")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    path = Path(args.path)
    try:
        if path.suffix == ".py":
            if args.header:
                print("error: --header only applies to .pyc files", file=sys.stderr)
                return 2
            code = compile_source(path.read_text(encoding="utf-8"), filename=str(path))
            header = None
        else:
            if args.header:
                header = parse_header(path.read_bytes())
                print(json.dumps(header.to_dict(), indent=2))
                return 0
            pyc = load_pyc(path)
            code = pyc.code
            header = pyc.header
    except FileNotFoundError:
        print(f"error: file not found: {path}", file=sys.stderr)
        return 2
    except (DecompilerError, SyntaxError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    report = analyze(code)
    if args.source:
        print(render_source(report))
    elif args.json:
        payload = {
            "path": str(path),
            "header": header.to_dict() if header else None,
            "instruction_count": report.instruction_count,
            "opcode_histogram": report.opcode_histogram(),
            "code": report.to_dict(),
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        if header is not None:
            kind = "hash-based" if header.hash_based else "timestamp-based"
            print(f"{path}: .pyc, {kind}, magic {header.magic.hex()}")
        print(render_text(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
