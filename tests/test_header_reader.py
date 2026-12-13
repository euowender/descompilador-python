import importlib.util
import marshal
import struct
import tempfile
import unittest
from pathlib import Path

from helpers import make_pyc

from descompilador import (
    InvalidPycError,
    UnsupportedMagicError,
    load_pyc,
    load_pyc_bytes,
    parse_header,
    walk_code_objects,
)


class HeaderTests(unittest.TestCase):
    def test_timestamp_header_fields(self):
        header = parse_header(make_pyc("x = 1\n", mtime=123456, size=6))
        self.assertFalse(header.hash_based)
        self.assertFalse(header.check_source)
        self.assertEqual(header.source_mtime, 123456)
        self.assertEqual(header.source_size, 6)
        self.assertIsNone(header.source_hash)
        self.assertEqual(header.magic, importlib.util.MAGIC_NUMBER)

    def test_hash_based_header_fields(self):
        header = parse_header(make_pyc("x = 1\n", flags=0b11))
        self.assertTrue(header.hash_based)
        self.assertTrue(header.check_source)
        self.assertEqual(header.source_hash, b"\x01\x02\x03\x04\x05\x06\x07\x08")
        self.assertIsNone(header.source_mtime)

    def test_short_file_is_rejected(self):
        with self.assertRaises(InvalidPycError):
            parse_header(b"\xcb\x0d\x0d")

    def test_foreign_magic_is_rejected_with_both_values(self):
        data = b"\x00\x00\x00\x00" + make_pyc("x = 1\n")[4:]
        with self.assertRaises(UnsupportedMagicError) as caught:
            parse_header(data)
        self.assertEqual(caught.exception.found, b"\x00\x00\x00\x00")
        self.assertEqual(caught.exception.expected, importlib.util.MAGIC_NUMBER)

    def test_header_dict_is_json_friendly(self):
        payload = parse_header(make_pyc("x = 1\n", flags=0b01)).to_dict()
        self.assertEqual(payload["source_hash"], "0102030405060708")
        self.assertTrue(payload["hash_based"])


class ReaderTests(unittest.TestCase):
    def test_loads_code_object(self):
        pyc = load_pyc_bytes(make_pyc("answer = 40 + 2\n"))
        self.assertEqual(pyc.code.co_name, "<module>")
        self.assertGreater(pyc.payload_size, 0)

    def test_missing_payload_is_rejected(self):
        with self.assertRaises(InvalidPycError):
            load_pyc_bytes(make_pyc("x = 1\n")[:16])

    def test_corrupt_payload_is_rejected(self):
        data = make_pyc("x = 1\n")[:16] + b"\xff\xff\xff"
        with self.assertRaises(InvalidPycError):
            load_pyc_bytes(data)

    def test_non_code_payload_is_rejected(self):
        header = importlib.util.MAGIC_NUMBER + struct.pack("<III", 0, 0, 0)
        with self.assertRaises(InvalidPycError):
            load_pyc_bytes(header + marshal.dumps({"not": "code"}))

    def test_load_from_disk_and_walk_nested(self):
        source = "def outer():\n    def inner():\n        return 1\n    return inner\n"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.pyc"
            path.write_bytes(make_pyc(source))
            pyc = load_pyc(path)
        names = [code.co_name for code in walk_code_objects(pyc.code)]
        self.assertEqual(names, ["<module>", "outer", "inner"])


if __name__ == "__main__":
    unittest.main()
