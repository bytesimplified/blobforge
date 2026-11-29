# Archive format

SQLite application_id is 0x42464F52 (unchanged from v1). user_version is 1 or 2.
Both formats contain blobs(digest, data) and entries(path, digest, size).
Version 2 adds format_metadata(key, value) with format=blobforge. No payload
rewrite occurs during migration. Unknown versions and unexpected schema objects
are rejected. Version 1 is read-only in 0.2; migrate explicitly after backup.
Migration uses BEGIN IMMEDIATE and commits the new marker and version together.

Rollback journal mode is the default for newly created archives. SQLite's
synchronous FULL and filesystem locking govern durability. A process dying
during a transaction leaves committed data intact on supported local storage;
hot journals must remain beside the archive. Recover opens read/write, lets
SQLite replay the journal, then verifies database and payload checksums.
This is not repair or authentication of arbitrary hostile databases.

Limits are per operation, not archive capacity quotas. Payloads are currently
materialized in memory, and metadata lists may grow with file count.
Extraction is non-overwriting, but not globally atomic. A trusted, stable root
is required; POSIX no-follow directory descriptors protect descendants and
Windows uses reparse-point checks. Do not open untrusted SQLite files using
outdated SQLite builds or run BlobForge with unnecessary privileges.
