"""Typed errors raised while reading compiled Python files."""


class DecompilerError(Exception):
    """Base class for every error this package raises on purpose."""


class InvalidPycError(DecompilerError):
    """The file is not a well-formed .pyc for this interpreter."""


class UnsupportedMagicError(InvalidPycError):
    """The .pyc magic number belongs to another Python version.

    Bytecode is not portable across CPython releases: opcode numbers,
    cache layouts and the code object format all change. Refusing the
    file is the honest behaviour; guessing would produce wrong output
    that still looks plausible.
    """

    def __init__(self, found: bytes, expected: bytes) -> None:
        self.found = found
        self.expected = expected
        super().__init__(
            "unsupported .pyc magic "
            f"{found.hex()} (this interpreter expects {expected.hex()}); "
            "recompile the source with this Python version"
        )
