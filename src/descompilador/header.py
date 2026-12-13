"""Parsing of the 16-byte .pyc header (PEP 552).

Layout since Python 3.7:

    bytes 0-3    magic number identifying the bytecode version
    bytes 4-7    bit field of flags (little endian)
    bytes 8-15   timestamp + source size, or an 8-byte source hash

Flag bit 0 selects hash-based invalidation; flag bit 1 (only meaningful
with bit 0) marks the hash as checked at import time. The header is
validated before any marshalled data is touched, so a file from another
Python version fails with a precise message instead of a marshal error.
"""

from __future__ import annotations

import importlib.util
import struct
from dataclasses import dataclass

from .errors import InvalidPycError, UnsupportedMagicError

HEADER_SIZE = 16
_FLAG_HASH_BASED = 0b01
_FLAG_CHECK_SOURCE = 0b10


@dataclass(frozen=True)
class PycHeader:
    magic: bytes
    flags: int
    hash_based: bool
    check_source: bool
    source_mtime: int | None
    source_size: int | None
    source_hash: bytes | None

    def to_dict(self) -> dict:
        return {
            "magic": self.magic.hex(),
            "flags": self.flags,
            "hash_based": self.hash_based,
            "check_source": self.check_source,
            "source_mtime": self.source_mtime,
            "source_size": self.source_size,
            "source_hash": self.source_hash.hex() if self.source_hash else None,
        }


def parse_header(data: bytes, *, expected_magic: bytes | None = None) -> PycHeader:
    """Parse and validate the header of raw .pyc bytes."""
    if len(data) < HEADER_SIZE:
        raise InvalidPycError(
            f"file too short for a .pyc header: {len(data)} byte(s), "
            f"expected at least {HEADER_SIZE}"
        )
    magic = data[0:4]
    expected = expected_magic if expected_magic is not None else importlib.util.MAGIC_NUMBER
    if magic != expected:
        raise UnsupportedMagicError(magic, expected)

    (flags,) = struct.unpack_from("<I", data, 4)
    hash_based = bool(flags & _FLAG_HASH_BASED)
    check_source = bool(flags & _FLAG_CHECK_SOURCE)
    if hash_based:
        return PycHeader(
            magic=magic,
            flags=flags,
            hash_based=True,
            check_source=check_source,
            source_mtime=None,
            source_size=None,
            source_hash=data[8:16],
        )
    source_mtime, source_size = struct.unpack_from("<II", data, 8)
    return PycHeader(
        magic=magic,
        flags=flags,
        hash_based=False,
        check_source=False,
        source_mtime=source_mtime,
        source_size=source_size,
        source_hash=None,
    )
