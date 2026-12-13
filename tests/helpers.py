import importlib.util
import marshal
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def make_pyc(source: str, *, flags: int = 0, mtime: int = 1_700_000_000, size: int | None = None) -> bytes:
    code = compile(source, "sample.py", "exec")
    if flags & 0b01:
        trailer = b"\x01\x02\x03\x04\x05\x06\x07\x08"
    else:
        trailer = struct.pack("<II", mtime, len(source) if size is None else size)
    return importlib.util.MAGIC_NUMBER + struct.pack("<I", flags) + trailer + marshal.dumps(code)
