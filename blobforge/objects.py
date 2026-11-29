"""Content-addressed storage operations, independent of the public API."""
from hashlib import sha256
import sqlite3

MAX_BYTES = 64 * 1024 * 1024
MAX_FILE_BYTES = 256 * 1024 * 1024
MAX_FILES = 1_000_000
MAX_TOTAL_BYTES = 64 * 1024**3


def validate_limits(max_bytes: int, max_files: int, max_total_bytes: int) -> None:
    if not 0 <= max_bytes <= MAX_FILE_BYTES:
        raise ValueError(f"max_bytes must be between 0 and {MAX_FILE_BYTES}")
    if max_files < 0 or max_total_bytes < 0:
        raise ValueError("operation limits must be nonnegative")


def checked_data(data: bytes, size: int, digest: str, name: str) -> bytes:
    if not isinstance(data, bytes) or len(data) != size or sha256(data).hexdigest() != digest:
        raise ValueError(f"corrupt object: {name}")
    return data


def store(db: sqlite3.Connection, name: str, data: bytes, replace: bool) -> None:
    digest = sha256(data).hexdigest()
    db.execute("INSERT OR IGNORE INTO blobs VALUES (?, ?)", (digest, data))
    existing = db.execute("SELECT data FROM blobs WHERE digest=?", (digest,)).fetchone()
    if existing is None or existing[0] != data:
        raise ValueError(f"corrupt or conflicting stored object: {digest}")
    sql = "INSERT INTO entries VALUES (?, ?, ?)"
    if replace:
        sql += " ON CONFLICT(path) DO UPDATE SET digest=excluded.digest, size=excluded.size"
    db.execute(sql, (name, digest, len(data)))


def collect(db: sqlite3.Connection) -> None:
    db.execute("DELETE FROM blobs WHERE NOT EXISTS "
               "(SELECT 1 FROM entries WHERE entries.digest = blobs.digest)")


def load(db: sqlite3.Connection, name: str, limit: int) -> bytes:
    row = db.execute("SELECT size, length(data), entries.digest, typeof(data) FROM entries "
                     "LEFT JOIN blobs USING(digest) WHERE path=?", (name,)).fetchone()
    if row is None:
        raise KeyError(name)
    size, actual, digest, kind = row
    if kind != "blob" or size != actual:
        raise ValueError(f"corrupt object: {name}")
    if size > limit:
        raise ValueError(f"file exceeds read limit: {name}")
    data = db.execute("SELECT data FROM blobs WHERE digest=?", (digest,)).fetchone()[0]
    return checked_data(data, size, digest, name)
