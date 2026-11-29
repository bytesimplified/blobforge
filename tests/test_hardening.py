"""Regression tests for format compatibility, failure and unsafe paths."""
from contextlib import closing
import sqlite3
import subprocess
import sys

import pytest

from blobforge import Archive
from blobforge import database, objects, paths
from blobforge.cli import main


@pytest.fixture
def archive(tmp_path):
    return Archive.create(tmp_path / "test.bf")


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "a.txt").write_bytes(b"hello")
    (root / "b.txt").write_bytes(b"world")
    return root


def test_legacy_migration(tmp_path, source):
    path = tmp_path / "legacy.bf"
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(database.SCHEMA_V1)
        db.execute(f"PRAGMA application_id={database.APPLICATION_ID}")
        db.execute("PRAGMA user_version=1")
        objects.store(db, "old", b"legacy", False)
    archive = Archive(path)
    assert archive.format_version() == 1
    assert archive.read("old") == b"legacy"
    with pytest.raises(database.FormatError, match="migrate"):
        archive.pack(source)
    assert archive.migrate() == 2
    assert archive.migrate() == 2
    assert archive.read("old") == b"legacy"
    assert archive.pack(source) == 2
    assert archive.verify() == []


def test_migration_rolls_back(tmp_path, monkeypatch):
    path = tmp_path / "legacy.bf"
    with closing(sqlite3.connect(path)) as db:
        db.executescript(database.SCHEMA_V1)
        db.execute(f"PRAGMA application_id={database.APPLICATION_ID}")
        db.execute("PRAGMA user_version=1")
    archive = Archive(path)
    monkeypatch.setattr(database, "MARKER", None)
    # Force failure after the CREATE TABLE, before version update.
    with pytest.raises(sqlite3.IntegrityError):
        archive.migrate()
    assert archive.format_version() == 1


def test_future_and_foreign_format(archive, tmp_path):
    with closing(sqlite3.connect(archive.path)) as db:
        db.execute("PRAGMA user_version=999")
    with pytest.raises(database.FormatError):
        archive.entries()
    foreign = tmp_path / "foreign.db"
    with closing(sqlite3.connect(foreign)) as db:
        db.execute("CREATE TABLE test (id INTEGER)")
    with pytest.raises(database.FormatError):
        Archive(foreign).entries()


def test_unexpected_schema(archive):
    with closing(sqlite3.connect(archive.path)) as db:
        db.execute("CREATE VIEW unexpected AS SELECT * FROM entries")
    with pytest.raises(database.FormatError):
        archive.entries()


def test_fault_injection_rolls_back(archive, source, monkeypatch):
    original = objects.store
    def fault(db, name, data, replace):
        original(db, name, data, replace)
        if name == "b.txt":
            raise KeyboardInterrupt
    monkeypatch.setattr(objects, "store", fault)
    with pytest.raises(KeyboardInterrupt):
        archive.pack(source)
    assert archive.entries() == []
    assert archive.stats()["unique_blobs"] == 0
    assert archive.recover() == []


def test_process_death_recovery(archive, source):
    archive.pack(source)
    script = """
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1], isolation_level=None)
db.execute('PRAGMA journal_mode=DELETE')
db.execute('PRAGMA synchronous=FULL')
db.execute('PRAGMA cache_size=2')
db.execute('BEGIN IMMEDIATE')
db.execute("UPDATE blobs SET data=zeroblob(2000000)")
db.execute("DELETE FROM entries")
os._exit(37)
"""
    proc = subprocess.run([sys.executable, "-c", script, str(archive.path)], check=False)
    assert proc.returncode == 37
    assert archive.recover() == []
    assert archive.read("a.txt") == b"hello"
    assert archive.read("b.txt") == b"world"


@pytest.mark.parametrize("name", ["../escape", "/abs", "a/../b", "a\\b", "C:x",
                                 "CON.txt", "dir/NUL", "a.", "a ", "a?b",
                                 "x//y", "a/\x01"])
def test_unsafe_name(name):
    with pytest.raises(ValueError):
        paths.safe_name(name, portable=True)


@pytest.mark.parametrize("names", [("a", "a/b"), ("a/b", "a"), ("A/x", "a/y"),
                                   ("é", "e\u0301")])
def test_collisions(names):
    with pytest.raises(ValueError):
        paths.validate_names(iter(names))


def test_limits(archive, source, tmp_path):
    with pytest.raises(ValueError):
        archive.pack(source, max_files=1)
    assert archive.entries() == []
    with pytest.raises(ValueError):
        archive.pack(source, max_total_bytes=6)
    assert archive.entries() == []
    archive.pack(source)
    with pytest.raises(ValueError):
        archive.read("a.txt", max_bytes=1)
    with pytest.raises(ValueError):
        archive.extract(tmp_path / "out", max_total_bytes=6)
    assert not (tmp_path / "out").exists()
    with pytest.raises(ValueError):
        archive.pack(source, max_bytes=objects.MAX_FILE_BYTES + 1)


def test_extraction_preflight(archive, source, tmp_path):
    archive.pack(source)
    root = tmp_path / "out"
    root.mkdir()
    (root / "b.txt").write_bytes(b"existing")
    with pytest.raises(FileExistsError):
        archive.extract(root)
    assert not (root / "a.txt").exists()
    assert (root / "b.txt").read_bytes() == b"existing"


def test_symlink(archive, source, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret").write_bytes(b"secret")
    try:
        (source / "link").symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    assert archive.pack(source) == 2
    root = tmp_path / "out"
    root.mkdir()
    (root / "a.txt").symlink_to(outside / "secret")
    with pytest.raises(ValueError):
        archive.extract(root)
    assert (outside / "secret").read_bytes() == b"secret"


def test_malicious_archive_entry(archive, tmp_path):
    with closing(sqlite3.connect(archive.path)) as db, db:
        objects.store(db, "../outside", b"bad", False)
    with pytest.raises(ValueError):
        archive.extract(tmp_path / "out")
    assert not (tmp_path / "outside").exists()
    assert archive.verify()


def test_cli(archive, source, tmp_path, capsys):
    path = str(archive.path)
    assert main(["format", path]) == 0
    assert main(["migrate", path]) == 0
    assert main(["pack", path, str(source)]) == 0
    assert main(["ls", path]) == 0
    assert main(["cat", path, "a.txt"]) == 0
    assert main(["stats", path]) == 0
    assert main(["verify", path]) == 0
    assert main(["recover", path]) == 0
    assert main(["extract", path, str(tmp_path / "out")]) == 0
    assert main(["rm", path, "*.txt"]) == 0
    assert main(["compact", path]) == 0
    assert main(["init", str(tmp_path / "new.bf")]) == 0
    assert main(["cat", path, "missing"]) == 1
    assert "Archive recovered" in capsys.readouterr().out
