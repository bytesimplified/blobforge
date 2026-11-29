import sqlite3
import tempfile
import unittest
from pathlib import Path

from blobforge import Archive


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.archive = Archive.create(self.root / "bundle.bf")

    def test_roundtrip_and_deduplication(self):
        (self.source / "a").write_bytes(b"hello")
        (self.source / "b").write_bytes(b"hello")
        self.assertEqual(self.archive.pack(self.source), 2)
        self.assertEqual(self.archive.stats()["unique_blobs"], 1)
        self.assertEqual(self.archive.stats()["deduplicated_bytes"], 5)
        self.assertEqual(self.archive.read("a"), b"hello")
        output = self.root / "output"
        self.assertEqual(self.archive.extract(output), 2)
        self.assertEqual((output / "b").read_bytes(), b"hello")
        self.assertEqual(self.archive.verify(), [])
        with self.assertRaises(FileExistsError):
            self.archive.extract(output)

    def test_atomic_import(self):
        (self.source / "a").write_bytes(b"x")
        (self.source / "z").write_bytes(b"too large")
        with self.assertRaises(ValueError):
            self.archive.pack(self.source, max_bytes=1)
        self.assertEqual(self.archive.entries(), [])
        self.assertEqual(self.archive.stats()["unique_blobs"], 0)

    def test_replace_and_remove(self):
        (self.source / "a").write_bytes(b"first")
        self.archive.pack(self.source)
        (self.source / "a").write_bytes(b"second")
        with self.assertRaises(sqlite3.IntegrityError):
            self.archive.pack(self.source)
        self.assertEqual(self.archive.read("a"), b"first")
        self.archive.pack(self.source, replace=True)
        self.assertEqual(self.archive.read("a"), b"second")
        self.assertEqual(self.archive.remove("a"), 1)
        self.assertEqual(self.archive.stats()["unique_blobs"], 0)
        self.archive.compact()

    def test_nested_and_empty_files(self):
        (self.source / "nested").mkdir()
        (self.source / "nested" / "empty.txt").touch()
        self.archive.pack(self.source)
        self.assertEqual(self.archive.read("nested/empty.txt"), b"")
        self.assertEqual(len(self.archive.entries("*.txt")), 1)

    def test_bad_path_and_corruption(self):
        with self.assertRaises(ValueError):
            self.archive.read("../escape")
        (self.source / "a").write_bytes(b"abc")
        self.archive.pack(self.source)
        with sqlite3.connect(self.archive.path) as db:
            db.execute("UPDATE blobs SET data=?", (b"bad",))
        self.assertTrue(self.archive.verify())
        with self.assertRaises(ValueError):
            self.archive.read("a")

    def test_no_create_on_read(self):
        missing = self.root / "missing.bf"
        with self.assertRaises(sqlite3.OperationalError):
            Archive(missing).entries()
        self.assertFalse(missing.exists())


if __name__ == "__main__":
    unittest.main()
