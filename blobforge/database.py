"""SQLite connection policy, archive format and transactional migration."""
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3

APPLICATION_ID = 0x42464F52
FORMAT_VERSION = 2
LEGACY_VERSION = 1
SCHEMA_V1 = """
CREATE TABLE blobs (digest TEXT PRIMARY KEY, data BLOB NOT NULL);
CREATE TABLE entries (
    path TEXT PRIMARY KEY,
    digest TEXT NOT NULL REFERENCES blobs(digest),
    size INTEGER NOT NULL CHECK (size >= 0)
);
CREATE INDEX entries_digest ON entries(digest);
"""
MIGRATION_2 = "CREATE TABLE format_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
MARKER = "blobforge"


class FormatError(ValueError):
    """Invalid or unsupported archive format."""


def version(db: sqlite3.Connection) -> int:
    if db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
        raise FormatError("not a BlobForge archive")
    current = int(db.execute("PRAGMA user_version").fetchone()[0])
    if current not in (LEGACY_VERSION, FORMAT_VERSION):
        raise FormatError(f"unsupported archive version: {current}")
    objects = db.execute(
        "SELECT name, type, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
    ).fetchall()
    expected = {"blobs", "entries"}
    if current == FORMAT_VERSION:
        expected.add("format_metadata")
    tables = {name for name, kind, _ in objects if kind == "table"}
    if tables != expected or any(
        kind not in ("table", "index")
        or (kind == "table" and not sql.upper().startswith("CREATE TABLE"))
        for _, kind, sql in objects
    ):
        raise FormatError("unexpected archive schema")
    for table, columns in (
        ("blobs", ["digest", "data"]),
        ("entries", ["path", "digest", "size"]),
        ("format_metadata", ["key", "value"]),
    ):
        if table in expected:
            actual = [r[1] for r in db.execute(f"PRAGMA table_info({table})")]
            if actual != columns:
                raise FormatError(f"invalid columns in {table}")
    if current == FORMAT_VERSION:
        marker = db.execute(
            "SELECT value FROM format_metadata WHERE key='format'"
        ).fetchone()
        if marker != (MARKER,):
            raise FormatError("invalid format marker")
    return current


def connect(path: Path, *, readonly: bool = False,
            allow_legacy: bool = False) -> sqlite3.Connection:
    mode = "ro" if readonly else "rw"
    db = sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True,
                         timeout=30, isolation_level=None)
    try:
        db.execute("PRAGMA trusted_schema = OFF")
        db.execute("PRAGMA foreign_keys = ON")
        current = version(db)
        if readonly:
            db.execute("PRAGMA query_only = ON")
        else:
            if current == LEGACY_VERSION and not allow_legacy:
                raise FormatError("format v1 is read-only; run blobforge migrate")
            db.execute("PRAGMA synchronous = FULL")
        return db
    except BaseException:
        db.close()
        raise


@contextmanager
def transaction(db: sqlite3.Connection, *, write: bool = False) -> Iterator[None]:
    """Explicit transaction, including rollback on interruption or commit failure."""
    db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
    try:
        yield
        db.commit()
    except BaseException:
        if db.in_transaction:
            db.rollback()
        raise


def create(path: Path) -> None:
    with path.open("xb"):
        pass
    try:
        with closing(sqlite3.connect(path, isolation_level=None)) as db:
            db.execute("PRAGMA synchronous = FULL")
            with transaction(db, write=True):
                for statement in SCHEMA_V1.split(";"):
                    if statement.strip():
                        db.execute(statement)
                db.execute(MIGRATION_2)
                db.execute("INSERT INTO format_metadata VALUES ('format', ?)", (MARKER,))
                db.execute(f"PRAGMA application_id = {APPLICATION_ID}")
                db.execute(f"PRAGMA user_version = {FORMAT_VERSION}")
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def migrate(path: Path) -> int:
    """Upgrade v1 atomically. Repeated calls are harmless."""
    with closing(connect(path, allow_legacy=True)) as db:
        with transaction(db, write=True):
            current = version(db)
            if current == LEGACY_VERSION:
                db.execute(MIGRATION_2)
                db.execute("INSERT INTO format_metadata VALUES ('format', ?)", (MARKER,))
                db.execute(f"PRAGMA user_version = {FORMAT_VERSION}")
            return version(db)
