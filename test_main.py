"""Tests for main.py: the entry image must be a 1024x1024 PNG <= 1 MiB."""

import os
import struct
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))


class TestEntryImage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = os.path.join(cls.tmp.name, "nested", "entry.png")
        subprocess.run(
            [sys.executable, os.path.join(HERE, "main.py"), cls.out],
            check=True, capture_output=True, text=True,
        )
        with open(cls.out, "rb") as fh:
            cls.data = fh.read()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_png_signature(self):
        self.assertEqual(self.data[:8], b"\x89PNG\r\n\x1a\n")

    def test_ihdr_dimensions_1024_square(self):
        self.assertEqual(self.data[12:16], b"IHDR")
        width, height = struct.unpack(">II", self.data[16:24])
        self.assertEqual((width, height), (1024, 1024))

    def test_size_at_most_1_mib(self):
        self.assertLessEqual(len(self.data), 1024 * 1024)
        self.assertGreater(len(self.data), 1024)  # not a blank stub

    def test_deterministic(self):
        again = os.path.join(self.tmp.name, "again.png")
        subprocess.run(
            [sys.executable, os.path.join(HERE, "main.py"), again],
            check=True, capture_output=True, text=True,
        )
        with open(again, "rb") as fh:
            self.assertEqual(fh.read(), self.data)


if __name__ == "__main__":
    unittest.main()
