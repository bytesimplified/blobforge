"""Transactional, content-addressed archives backed by SQLite."""
from contextlib import closing
from fnmatch import fnmatchcase
from hashlib import sha256
from pathlib import Path, PurePosixPath
import sqlite3

APPLICATION_ID = 0x42464F52
MAX_BYTES = 64 * 1024 * 1024

SCHEMA = """
CREATE TABLE blobs (
    digest TEXT PRIMARY KEY,
    data BLOB NOT NULL
);
CREATE TABLE entries (
    path TEXT PRIMARY KEY,
    digest TEXT NOT NULL REFERENCES blobs(digest),
    size INTEGER NOT NULL CHECK (size >= 0)
);
CREATE INDEX entries_digest ON entries(digest);
PRAGMA application_id = 1111904082;
PRAGMA user_version = 1;
"""


def safe_name(name):
    p = PurePosixPath(name)
    if (not name or p.is_absolute() or "\\" in name or ":" in name
            or any(part in ("", ".", "..") for part in name.split("/"))
            or any(ord(c) < 32 for c in name)):
        raise ValueError(f"unsafe archive path: {name!r}")
    return p


class Archive:
    def __init__(self, path):
        self.path = Path(path).resolve()

    @classmethod
    def create(cls, path):
        archive = cls(path)
        with archive.path.open("xb"):
            pass
        try:
            with closing(sqlite3.connect(archive.path)) as db:
                db.executescript("BEGIN;\n" + SCHEMA + "\nCOMMIT;")
        except Exception:
            archive.path.unlink(missing_ok=True)
            raise
        return archive

    def _connect(self, readonly=False):
        mode = "ro" if readonly else "rw"
        db = sqlite3.connect(self.path.as_uri() + "?mode=" + mode, uri=True,
                             timeout=30)
        try:
            if (db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID
                    or db.execute("PRAGMA user_version").fetchone()[0] != 1):
                raise ValueError("not a supported BlobForge archive")
            db.execute("PRAGMA foreign_keys = ON")
            if not readonly:
                db.execute("PRAGMA synchronous = FULL")
            return db
        except Exception:
            db.close()
            raise

    @staticmethod
    def _gc(db):
        db.execute("DELETE FROM blobs WHERE NOT EXISTS "
                   "(SELECT 1 FROM entries WHERE entries.digest = blobs.digest)")

    def pack(self, directory, *, replace=False, max_bytes=MAX_BYTES):
        """Import regular files atomically. Existing names require replace=True."""
        root = Path(directory).resolve(strict=True)
        if not root.is_dir():
            raise ValueError("source must be a directory")
        if self.path.is_relative_to(root):
            raise ValueError("archive must be outside source directory")
        if max_bytes < 0:
            raise ValueError("max_bytes must be nonnegative")
        count = 0
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for path in sorted(root.rglob("*")):
                if path.is_symlink() or not path.is_file():
                    continue
                name = path.relative_to(root).as_posix()
                safe_name(name)
                with path.open("rb") as stream:
                    data = stream.read(max_bytes + 1)
                if len(data) > max_bytes:
                    raise ValueError(f"file exceeds limit: {name}")
                digest = sha256(data).hexdigest()
                db.execute("INSERT OR IGNORE INTO blobs VALUES (?, ?)",
                           (digest, data))
                if replace:
                    db.execute("INSERT INTO entries VALUES (?, ?, ?) "
                               "ON CONFLICT(path) DO UPDATE SET "
                               "digest=excluded.digest, size=excluded.size",
                               (name, digest, len(data)))
                else:
                    db.execute("INSERT INTO entries VALUES (?, ?, ?)",
                               (name, digest, len(data)))
                count += 1
            self._gc(db)
        return count

    def entries(self, pattern="*"):
        with closing(self._connect(readonly=True)) as db:
            return [dict(path=p, size=s, sha256=d)
                    for p, s, d in db.execute(
                        "SELECT path, size, digest FROM entries ORDER BY path")
                    if fnmatchcase(p, pattern)]

    def read(self, name):
        safe_name(name)
        with closing(self._connect(readonly=True)) as db:
            row = db.execute("SELECT data, size, entries.digest FROM entries "
                             "JOIN blobs USING(digest) WHERE path=?", (name,)).fetchone()
            if row is None:
                raise KeyError(name)
            data, size, digest = row
            if len(data) != size or sha256(data).hexdigest() != digest:
                raise ValueError(f"corrupt object: {name}")
            return data

    def extract(self, directory, pattern="*"):
        """Extract matching files to a trusted directory; never overwrite."""
        root = Path(directory).resolve()
        count = 0
        with closing(self._connect(readonly=True)) as db:
            db.execute("BEGIN")
            rows = db.execute("SELECT path, data, size, entries.digest FROM entries "
                              "JOIN blobs USING(digest) ORDER BY path")
            for name, data, size, digest in rows:
                if not fnmatchcase(name, pattern):
                    continue
                parts = safe_name(name).parts
                target = root.joinpath(*parts)
                if not target.resolve().is_relative_to(root):
                    raise ValueError(f"unsafe extraction target: {name}")
                current = root
                for part in parts:
                    current = current / part
                    if current.is_symlink():
                        raise ValueError(f"symlink extraction target: {name}")
                if len(data) != size or sha256(data).hexdigest() != digest:
                    raise ValueError(f"corrupt object: {name}")
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as stream:
                    try:
                        stream.write(data)
                    except Exception:
                        target.unlink(missing_ok=True)
                        raise
                count += 1
        return count

    def remove(self, pattern):
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            names = [p for (p,) in db.execute("SELECT path FROM entries")
                     if fnmatchcase(p, pattern)]
            db.executemany("DELETE FROM entries WHERE path=?", ((p,) for p in names))
            self._gc(db)
        return len(names)

    def stats(self):
        with closing(self._connect(readonly=True)) as db:
            db.execute("BEGIN")
            count, logical = db.execute(
                "SELECT count(*), coalesce(sum(size),0) FROM entries").fetchone()
            unique, physical = db.execute(
                "SELECT count(*), coalesce(sum(length(data)),0) FROM blobs").fetchone()
            return dict(files=count, unique_blobs=unique, logical_bytes=logical,
                        unique_payload_bytes=physical, deduplicated_bytes=logical-physical,
                        archive_bytes=self.path.stat().st_size)

    def verify(self):
        errors = []
        with closing(self._connect(readonly=True)) as db:
            db.execute("BEGIN")
            errors.extend(row[0] for row in db.execute("PRAGMA integrity_check")
                          if row[0] != "ok")
            errors.extend(str(row) for row in db.execute("PRAGMA foreign_key_check"))
            for digest, data in db.execute("SELECT digest, data FROM blobs"):
                if sha256(data).hexdigest() != digest:
                    errors.append(f"hash mismatch: {digest}")
            for name, size, actual in db.execute(
                    "SELECT path, size, length(data) FROM entries JOIN blobs USING(digest)"):
                try:
                    safe_name(name)
                except ValueError as exc:
                    errors.append(str(exc))
                if size != actual:
                    errors.append(f"size mismatch: {name}")
        return errors

    def compact(self):
        with closing(self._connect()) as db:
            db.execute("VACUUM")
