"""Loading code objects from .pyc files and from source text.

Security note: the payload of a .pyc is marshalled data. ``marshal``
is not a safe format for untrusted input, so this reader must only be
pointed at files the operator already trusts. The header check runs
first, and the unmarshalled object must be a code object, but neither
step makes a hostile .pyc safe to open.
"""

from __future__ import annotations

import marshal
import types
from dataclasses import dataclass
from pathlib import Path

from .errors import InvalidPycError
from .header import HEADER_SIZE, PycHeader, parse_header


@dataclass(frozen=True)
class PycFile:
    path: str
    header: PycHeader
    code: types.CodeType
    payload_size: int


def load_pyc_bytes(data: bytes, *, path: str = "<bytes>") -> PycFile:
    header = parse_header(data)
    payload = data[HEADER_SIZE:]
    if not payload:
        raise InvalidPycError("missing marshalled code object after the header")
    try:
        code = marshal.loads(payload)
    except (ValueError, EOFError, TypeError) as exc:
        raise InvalidPycError(f"corrupt marshalled payload: {exc}") from exc
    if not isinstance(code, types.CodeType):
        raise InvalidPycError(
            f"payload is a {type(code).__name__}, not a code object"
        )
    return PycFile(path=path, header=header, code=code, payload_size=len(payload))


def load_pyc(path: str | Path) -> PycFile:
    file_path = Path(path)
    return load_pyc_bytes(file_path.read_bytes(), path=str(file_path))


def compile_source(source: str, *, filename: str = "<source>") -> types.CodeType:
    """Compile source text without executing it (for .py inputs)."""
    return compile(source, filename, "exec", dont_inherit=True)


def nested_code_objects(code: types.CodeType) -> list[types.CodeType]:
    """Every code object nested directly in ``code``, in constant order."""
    return [const for const in code.co_consts if isinstance(const, types.CodeType)]


def walk_code_objects(code: types.CodeType):
    """Yield ``code`` and, depth-first, every nested code object."""
    yield code
    for child in nested_code_objects(code):
        yield from walk_code_objects(child)
