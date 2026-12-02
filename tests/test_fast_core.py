"""Pruebas para botstickers.media.fast_core (Rust opcional / fallback Python) y main.py."""

from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path

from botstickers.media import fast_core


class TestFastCore(unittest.TestCase):
    def test_fast_hash_file_matches_sha256(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "sample.bin"
            payload = b"botstickers-payload-" * 5000
            p.write_bytes(payload)
            expected = hashlib.sha256(payload).hexdigest()
            self.assertEqual(fast_core.fast_hash_file(p), expected)

    def test_prevalidate_media_file_cases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            # No existe
            ok, _msg, size = fast_core.prevalidate_media_file(root / "missing.mp4")
            self.assertFalse(ok)
            self.assertEqual(size, 0)

            # Vacío
            empty = root / "empty.mp4"
            empty.write_bytes(b"")
            ok, _msg, size = fast_core.prevalidate_media_file(empty)
            self.assertFalse(ok)
            self.assertEqual(size, 0)

            # PNG válido
            png = root / "ok.png"
            png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
            ok, kind, size = fast_core.prevalidate_media_file(png, max_bytes=1024)
            self.assertTrue(ok)
            self.assertEqual(kind, "png")
            self.assertEqual(size, 40)

            # Supera max_bytes
            ok, _msg, size = fast_core.prevalidate_media_file(png, max_bytes=10)
            self.assertFalse(ok)
            self.assertEqual(size, 40)

            # MP4 válido (ftyp)
            mp4 = root / "ok.mp4"
            mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 16)
            ok, kind, _size = fast_core.prevalidate_media_file(mp4)
            self.assertTrue(ok)
            self.assertEqual(kind, "mp4")

            # Cabecera desconocida
            bad = root / "bad.dat"
            bad.write_bytes(b"NOT_A_MEDIA_FILE")
            ok, _msg, _size = fast_core.prevalidate_media_file(bad)
            self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
