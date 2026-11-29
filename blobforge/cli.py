"""Command line interface for BlobForge."""
import argparse
import json
import sqlite3
import sys

from .archive import Archive
from .objects import MAX_BYTES, MAX_FILES, MAX_TOTAL_BYTES, MAX_FILE_BYTES


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="blobforge",
        description="Manage portable SQLite small-file archives.")
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("init", "pack", "ls", "cat", "extract", "rm", "stats", "verify", "compact", "format", "migrate", "recover"):
        p = sub.add_parser(command)
        p.add_argument("archive")
        if command == "pack":
            p.add_argument("directory")
            p.add_argument("--replace", action="store_true")
            p.add_argument("--max-bytes", type=int, default=MAX_BYTES)
            p.add_argument("--max-files", type=int, default=MAX_FILES)
            p.add_argument("--max-total-bytes", type=int, default=MAX_TOTAL_BYTES)
        elif command == "extract":
            p.add_argument("directory")
            p.add_argument("--glob", default="*")
            p.add_argument("--max-bytes", type=int, default=MAX_FILE_BYTES)
            p.add_argument("--max-files", type=int, default=MAX_FILES)
            p.add_argument("--max-total-bytes", type=int, default=MAX_TOTAL_BYTES)
        elif command == "ls":
            p.add_argument("--glob", default="*")
        elif command == "cat":
            p.add_argument("path")
        elif command == "rm":
            p.add_argument("glob")
    args = parser.parse_args(argv)
    archive = Archive(args.archive)
    try:
        match args.command:
            case "init":
                Archive.create(args.archive)
                print("Archive created.")
            case "pack":
                print(f"Packed {archive.pack(args.directory, replace=args.replace, max_bytes=args.max_bytes, max_files=args.max_files, max_total_bytes=args.max_total_bytes)} files.")
            case "ls":
                for entry in archive.entries(args.glob):
                    print(f"{entry['size']:>12}  {entry['path']}")
            case "cat":
                sys.stdout.buffer.write(archive.read(args.path))
            case "extract":
                print(f"Extracted {archive.extract(args.directory, args.glob, max_bytes=args.max_bytes, max_files=args.max_files, max_total_bytes=args.max_total_bytes)} files.")
            case "rm":
                print(f"Removed {archive.remove(args.glob)} files.")
            case "stats":
                print(json.dumps(archive.stats(), indent=2))
            case "verify":
                errors = archive.verify()
                if errors:
                    print("\n".join(errors), file=sys.stderr)
                    return 1
                print("Archive integrity verified.")
            case "format":
                print(archive.format_version())
            case "migrate":
                print(f"Archive format: {archive.migrate()}")
            case "recover":
                errors = archive.recover()
                if errors:
                    print("\n".join(errors), file=sys.stderr)
                    return 1
                print("Archive recovered and integrity verified.")
            case "compact":
                archive.compact()
                print("Archive compacted.")
    except (OSError, ValueError, KeyError, sqlite3.Error) as exc:
        print(f"blobforge: {exc}", file=sys.stderr)
        return 1
    return 0
