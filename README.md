# BlobForge

A Python storage-engine experiment comparing SQLite BLOBs with individual filesystem objects, and exploring size-based hybrid routing.

## Status

Early-stage experimental project. Performance depends on hardware, filesystem, cache state, durability settings, and workload. No speedup is assumed or guaranteed.

## Reference

- [SQLite: 35% Faster Than the Filesystem](https://sqlite.org/fasterthanfs.html)
- [Internal versus external BLOBs](https://sqlite.org/intern-v-extern-blob.html)
