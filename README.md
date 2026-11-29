# BlobForge

**One archive. Thousands of small files. Random access without unpacking.**

BlobForge is a Python CLI and library for bundling small files into a portable,
transactional SQLite archive. It is useful for scraped HTML, JSON datasets,
thumbnails, logs, application assets and document chunks. It is not a
filesystem benchmark or a replacement for a general-purpose filesystem.

## Quick start

Requires Python 3.10+. No runtime dependencies outside the standard library.

```bash
git clone https://github.com/bytesimplified/blobforge.git
cd blobforge
python -m pip install .
blobforge init dataset.bf
blobforge pack dataset.bf ./my-small-files
blobforge ls dataset.bf --glob '*.json'
blobforge cat dataset.bf nested/example.json
blobforge stats dataset.bf
blobforge verify dataset.bf
blobforge extract dataset.bf ./restored --glob '*.json'
```

Keep the archive outside the source directory. The source directory must
exist. You can also use `python -m blobforge` without installing the package.

## What it does

| Command | Purpose |
| --- | --- |
| init | Create an empty archive, refusing to overwrite |
| pack | Import regular files in one transaction |
| pack --replace | Update existing archive paths without removing other entries |
| ls --glob | Filter and list stored paths |
| cat | Read a single object to standard output |
| extract --glob | Extract selected objects, refusing to overwrite |
| rm | Remove paths matching a shell-style pattern |
| stats | Report file count, unique bytes and archive size |
| verify | Check SQLite integrity, foreign keys and SHA-256 payloads |
| compact | Reclaim unused database pages |

Quote wildcard patterns so the shell does not expand them. Glob patterns match
the entire stored relative path and can match across directory separators.

## Python API

```python
from blobforge import Archive

archive = Archive.create("assets.bf")
archive.pack("assets")
print(archive.entries("*.json"))
data = archive.read("config.json")
archive.extract("restored")
assert not archive.verify()
```

## Design

Relative paths refer to SHA-256-addressed BLOBs. Identical payloads share one
stored copy. Batch imports and removals are transactional. SQLite provides
indexed lookup and durable rollback journaling on supported storage; archive
readers do not need to unpack other objects. No performance advantage is
guaranteed, but the design avoids opening a separate file for each stored object.

## Scope and limitations

- Intended for small regular files; default per-file limit is 64 MiB, configurable
  using `pack --max-bytes`. Each payload is read into memory.
- Preserves relative paths and contents, not timestamps, permissions, symlinks
  or empty directories. Packing skips symlinks. Use a trusted, stable source
  and extraction directory; concurrent filesystem modifications are unsupported.
- Import and removal are atomic; extraction is not a single transaction and
  may leave successfully extracted files if a later file fails.
- Archive mutations serialize through SQLite's single-writer model.
  Use a local filesystem with reliable file locking. Copy archives only while
  closed and not being modified; a live database may have a journal.
- No compression, encryption, FUSE mount, remote synchronization or published
  PyPI release yet. SHA-256 checks detect accidental corruption, not malicious
  changes by someone who can rewrite the database.
- Early-stage software; retain independent backups of important data.

## Development

```bash
python -m unittest discover -s tests -v
```

## Inspiration

[SQLite: 35% Faster Than the Filesystem](https://sqlite.org/fasterthanfs.html)
and [Internal versus external BLOBs](https://sqlite.org/intern-v-extern-blob.html).
