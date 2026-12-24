# Changelog

All notable changes to this project are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Each phase of the
implementation plan ends with a tag (v0.1 … v1.0).

## [Unreleased]

### Added
- `AtlasDB`, the storage engine: memtable, WAL, flush to immutable segments, manifest,
  and recovery on open. It passes the shared contract tests.
- Segment format with data blocks, a sparse index, a Bloom filter per segment, a meta
  block and a checksummed footer.
- Leveled compaction: L0 compacts into L1 at `l0_compaction_trigger` files, and each
  level n >= 1 compacts into n+1 when it exceeds `level_base_bytes * level_size_ratio^(n-1)`.
  Tombstones are dropped once nothing older can exist below them. `compact_all()` pushes
  everything to the last level. `check_invariants()` verifies level ordering, and
  `stats()` reports write amplification.
- Snapshots: `db.snapshot()` returns a read view (`get`, `scan`) fixed at one seqno.
  Compaction keeps the versions live snapshots can see; `release()` (or `with`, or
  garbage collection) frees them. `compact_all()` also rewrites the last level so
  versions held only for released snapshots are dropped.
- WAL format version header (`ATLW`, version 1).
- `Options` for durability, memtable, segment and compaction settings.
- Engine tests: 10k-op oracle runs with reopens, a simulated crash at every storage call,
  crash during recovery, power loss without sync, and a SIGKILL harness for the engine.
- `KVStore` contract, in-memory reference oracle and contract tests (ADR 0001).
- WAL record format with CRC-32 framing, `WalWriter` with fault poisoning, and
  `read_wal` / `truncate_wal` torn-tail handling (ADR 0002).
- `SIGKILL` crash harness with an ack protocol and a harness self-test (ADR 0003).
- GitHub Actions CI on every PR and a nightly 500-trial crash soak.
- LICENSE, CHANGELOG and `docs/vocabulary.md`.
- ADR 0004 (language and platform, D1), ADR 0005 (failure model, D2) and
  the decision register in `docs/decisions/`.

### Changed
- All file I/O goes through `atlas.storage` (`OsStorage`, and `SimStorage` for tests,
  which simulates power loss and injects faults). `fileio.py` is removed.

### Fixed
- The manifest publish now syncs the directory before the rename as well as after it.
  Directory changes may persist in any order, so a crash could otherwise keep the new
  manifest but lose a segment it lists.
- Creating a WAL file now syncs the directory; before, power loss could drop the
  whole file, including synced records.
- `.gitignore` had two patterns merged on one line, so build output
  (`*.egg-info/`) was committed. It is now ignored and untracked.
