"""Portable names, bounded regular-file reads and no-overwrite extraction."""
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
import os
import stat
import unicodedata

_RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
    prefix + digit for prefix in ("COM", "LPT") for digit in "123456789¹²³"
}
MAX_PATH_BYTES = 4096
MAX_DEPTH = 128


def safe_name(name: str, *, portable: bool = False) -> PurePosixPath:
    parts = name.split("/")
    if (not name or len(name.encode("utf-8")) > MAX_PATH_BYTES
            or len(parts) > MAX_DEPTH or "\\" in name or ":" in name
            or any(p in ("", ".", "..") for p in parts)
            or any(ord(c) < 32 or ord(c) == 127 for c in name)):
        raise ValueError(f"unsafe archive path: {name!r}")
    if portable:
        for part in parts:
            if (part.endswith((" ", ".")) or any(c in '<>"|?*' for c in part)
                    or part.split(".")[0].rstrip(" ").upper() in _RESERVED
                    or len(part.encode("utf-8")) > 255):
                raise ValueError(f"nonportable archive path: {name!r}")
    return PurePosixPath(name)


def is_link(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & 0x400
    )


def canonical_root(path: Path) -> Path:
    # The caller chooses the root; system aliases above it (e.g. /var) are allowed.
    if path.exists() or path.is_symlink():
        if is_link(path):
            raise ValueError(f"symlink or reparse point: {path}")
    return path.resolve()


def check_ancestors(path: Path) -> None:
    for item in (*reversed(path.parents), path):
        try:
            if is_link(item):
                raise ValueError(f"symlink or reparse point: {item}")
        except FileNotFoundError:
            continue


def source_files(root: Path) -> Iterator[Path]:
    def raise_error(error: OSError) -> None:
        raise error
    for directory, dirs, files in os.walk(root, followlinks=False, onerror=raise_error):
        parent = Path(directory)
        dirs[:] = sorted(d for d in dirs if not is_link(parent / d))
        for filename in sorted(files):
            path = parent / filename
            if not is_link(path) and stat.S_ISREG(path.lstat().st_mode):
                yield path


def read_regular(path: Path, limit: int) -> bytes:
    check_ancestors(path)
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise ValueError(f"not a regular file: {path}")
        if before.st_size > limit:
            raise ValueError(f"file exceeds limit: {path}")
        data = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
        if (len(data) > limit or len(data) != before.st_size
                or before.st_size != after.st_size
                or before.st_mtime_ns != after.st_mtime_ns):
            raise ValueError(f"file changed during import or exceeds limit: {path}")
        return data


def portable_key(name: str) -> str:
    return unicodedata.normalize("NFC", name).casefold()


def validate_names(names: Iterator[str]) -> None:
    """Reject file/directory and case/normalization collisions before writing."""
    seen: dict[str, str] = {}
    files: set[str] = set()
    for name in names:
        parts = safe_name(name, portable=True).parts
        for i in range(1, len(parts) + 1):
            prefix = "/".join(parts[:i])
            key = portable_key(prefix)
            if key in seen and seen[key] != prefix:
                raise ValueError(f"portable path collision: {name}")
            if key in files:
                raise ValueError(f"file/directory collision: {name}")
            if i == len(parts):
                if key in seen:
                    raise ValueError(f"file/directory collision: {name}")
                files.add(key)
            seen[key] = prefix


def extract_file(root: Path, name: str, data: bytes) -> None:
    """POSIX uses directory descriptors; Windows requires a stable trusted root."""
    parts = safe_name(name, portable=True).parts
    # Validate before resolving so existing symlinks and reparse points are rejected.
    check_ancestors(root)
    root.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        fd = os.open(root, flags)
        try:
            for part in parts[:-1]:
                try:
                    os.mkdir(part, dir_fd=fd)
                except FileExistsError:
                    pass
                next_fd = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = next_fd
            leaf = parts[-1]
            output = os.open(leaf, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                             os.O_NOFOLLOW, 0o600, dir_fd=fd)
            try:
                with os.fdopen(output, "wb") as stream:
                    stream.write(data)
            except BaseException:
                os.unlink(leaf, dir_fd=fd)
                raise
        finally:
            os.close(fd)
    else:
        target = root.joinpath(*parts)
        check_ancestors(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        check_ancestors(target)
        with target.open("xb") as stream:
            try:
                stream.write(data)
            except BaseException:
                stream.close()
                target.unlink(missing_ok=True)
                raise
