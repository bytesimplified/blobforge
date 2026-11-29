"""Public transactional archive API."""
from contextlib import closing
from fnmatch import fnmatchcase
from hashlib import sha256
from pathlib import Path
import sqlite3
from typing import TypedDict

from . import database, objects, paths
from .objects import MAX_BYTES, MAX_FILES, MAX_TOTAL_BYTES


class Entry(TypedDict):
    path: str
    size: int
    sha256: str


class Archive:
    def __init__(self, path: str | Path):
        self.path = Path(path).resolve()

    @classmethod
    def create(cls, path: str | Path) -> "Archive":
        archive = cls(path)
        database.create(archive.path)
        return archive

    def _connect(self, readonly: bool = False) -> sqlite3.Connection:
        return database.connect(self.path, readonly=readonly)

    def format_version(self) -> int:
        with closing(self._connect(readonly=True)) as db:
            return database.version(db)

    def migrate(self) -> int:
        return database.migrate(self.path)

    def recover(self) -> list[str]:
        """Open writable to allow SQLite hot-journal recovery, then verify."""
        with closing(database.connect(self.path, allow_legacy=True)) as db:
            with database.transaction(db, write=True):
                pass
        return self.verify()

    def pack(self, directory: str | Path, *, replace: bool = False,
             max_bytes: int = MAX_BYTES, max_files: int = MAX_FILES,
             max_total_bytes: int = MAX_TOTAL_BYTES) -> int:
        root = paths.canonical_root(Path(directory))
        root = root.resolve(strict=True)
        if not root.is_dir():
            raise ValueError("source must be a directory")
        if self.path.is_relative_to(root):
            raise ValueError("archive must be outside source directory")
        objects.validate_limits(max_bytes, max_files, max_total_bytes)
        count = total = 0
        with closing(self._connect()) as db, database.transaction(db, write=True):
            for path in paths.source_files(root):
                name = path.relative_to(root).as_posix()
                paths.safe_name(name, portable=True)
                if count >= max_files:
                    raise ValueError("file count limit exceeded")
                data = paths.read_regular(path, min(max_bytes, max_total_bytes - total))
                total += len(data)
                objects.store(db, name, data, replace)
                count += 1
            paths.validate_names(p for (p,) in db.execute("SELECT path FROM entries"))
            objects.collect(db)
        return count

    def entries(self, pattern: str = "*") -> list[Entry]:
        with closing(self._connect(readonly=True)) as db:
            return [Entry(path=p, size=s, sha256=d)
                    for p, s, d in db.execute(
                        "SELECT path, size, digest FROM entries ORDER BY path")
                    if fnmatchcase(p, pattern)]

    def read(self, name: str, *, max_bytes: int = objects.MAX_FILE_BYTES) -> bytes:
        paths.safe_name(name)
        objects.validate_limits(max_bytes, 0, 0)
        with closing(self._connect(readonly=True)) as db, database.transaction(db):
            return objects.load(db, name, max_bytes)

    def extract(self, directory: str | Path, pattern: str = "*", *,
                max_bytes: int = objects.MAX_FILE_BYTES, max_files: int = MAX_FILES,
                max_total_bytes: int = MAX_TOTAL_BYTES) -> int:
        root = paths.canonical_root(Path(directory))
        objects.validate_limits(max_bytes, max_files, max_total_bytes)
        with closing(self._connect(readonly=True)) as db, database.transaction(db):
            names: list[str] = []
            total = 0
            for name, size, actual in db.execute(
                "SELECT path, size, length(data) FROM entries LEFT JOIN blobs USING(digest)"
            ):
                if not fnmatchcase(name, pattern):
                    continue
                if not isinstance(size, int) or size < 0 or size != actual:
                    raise ValueError(f"corrupt object: {name}")
                total += size
                if size > max_bytes or total > max_total_bytes or len(names) >= max_files:
                    raise ValueError("extraction resource limit exceeded")
                names.append(name)
            paths.validate_names(iter(names))
            for name in names:
                target = root.joinpath(*paths.safe_name(name, portable=True).parts)
                paths.check_ancestors(target)
                if target.exists():
                    raise FileExistsError(target)
            for name in sorted(names):
                paths.extract_file(root, name, objects.load(db, name, max_bytes))
            return len(names)

    def remove(self, pattern: str) -> int:
        with closing(self._connect()) as db, database.transaction(db, write=True):
            names = [p for (p,) in db.execute("SELECT path FROM entries")
                     if fnmatchcase(p, pattern)]
            db.executemany("DELETE FROM entries WHERE path=?", ((p,) for p in names))
            objects.collect(db)
            return len(names)

    def stats(self) -> dict[str, int]:
        with closing(self._connect(readonly=True)) as db, database.transaction(db):
            count, logical = db.execute(
                "SELECT count(*), coalesce(sum(size),0) FROM entries").fetchone()
            unique, physical = db.execute(
                "SELECT count(*), coalesce(sum(length(data)),0) FROM blobs").fetchone()
            return dict(files=count, unique_blobs=unique, logical_bytes=logical,
                        unique_payload_bytes=physical, deduplicated_bytes=logical-physical,
                        archive_bytes=self.path.stat().st_size)

    def verify(self) -> list[str]:
        errors: list[str] = []
        with closing(self._connect(readonly=True)) as db, database.transaction(db):
            errors.extend(row[0] for row in db.execute("PRAGMA integrity_check")
                          if row[0] != "ok")
            errors.extend(str(row) for row in db.execute("PRAGMA foreign_key_check"))
            for digest, size, kind in db.execute("SELECT digest, length(data), typeof(data) FROM blobs"):
                if kind != "blob" or size > objects.MAX_FILE_BYTES:
                    errors.append(f"invalid or oversized blob: {digest}")
                    continue
                data = db.execute("SELECT data FROM blobs WHERE digest=?", (digest,)).fetchone()[0]
                if sha256(data).hexdigest() != digest:
                    errors.append(f"hash mismatch: {digest}")
            for name, size, actual in db.execute(
                    "SELECT path, size, length(data) FROM entries LEFT JOIN blobs USING(digest)"):
                try:
                    paths.safe_name(name)
                except ValueError as exc:
                    errors.append(str(exc))
                if size != actual:
                    errors.append(f"size mismatch: {name}")
            try:
                paths.validate_names(p for (p,) in db.execute("SELECT path FROM entries"))
            except ValueError as exc:
                errors.append(str(exc))
        return errors

    def compact(self) -> None:
        with closing(self._connect()) as db:
            db.execute("VACUUM")
