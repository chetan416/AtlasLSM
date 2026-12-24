# Atlas LSM

[![CI](https://github.com/chetan416/AtlasLSM/actions/workflows/ci.yml/badge.svg)](https://github.com/chetan416/AtlasLSM/actions/workflows/ci.yml)
[![Crash soak](https://github.com/chetan416/AtlasLSM/actions/workflows/crash-soak.yml/badge.svg)](https://github.com/chetan416/AtlasLSM/actions/workflows/crash-soak.yml)
![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12-blue)
![License](https://img.shields.io/badge/license-MIT-green)

Atlas is an embedded, ordered key-value store built on a log-structured merge tree (LSM
tree), written in Python with only the standard library. Its central promise:

> **A write that has been acknowledged is never lost**: not when the process is killed
> at any instruction, and not on power loss when writes are synced (the default).

Every guarantee below is backed by tests that try to break it, including a simulated
power cut at every single storage call and real `SIGKILL` crash cycles.

## Usage

```python
from atlas import AtlasDB, Options, WriteBatch

with AtlasDB("/tmp/mydb") as db:
    db.put(b"user:1", b"alice")
    db.put(b"user:2", b"bob")
    db.delete(b"user:2")

    db.get(b"user:1")                      # b"alice"
    list(db.scan(b"user:", b"user;"))      # [(b"user:1", b"alice")]

    with db.snapshot() as snap:            # a consistent view at this point in time
        db.put(b"user:1", b"carol")
        snap.get(b"user:1")                # still b"alice"

    # Group commit: many ops, one WAL sync. Durable together once write() returns;
    # not atomic: a crash *during* write() may keep a prefix of the batch.
    db.write(WriteBatch().put(b"a", b"1").put(b"b", b"2").delete(b"user:1"))

    db.stats()                             # files per level, write amplification, ...
```

Keys and values are `bytes`: keys are 1 byte to 64 KiB, values 0 bytes to 1 MiB. Keys are
ordered byte by byte. `scan(start, end)` is half-open and point-in-time.

## Guarantees

| Failure | Guarantee | Evidence |
|---|---|---|
| Process crash (`SIGKILL`, OOM kill, exception) | No acknowledged write is lost, under every sync setting | Real `SIGKILL` harness for the WAL and the whole engine (`tests/test_crash.py`) |
| Power loss, `sync_every_write=True` (default) | No acknowledged write is lost | Simulated power cut at every storage call, with unsynced data and directory changes surviving in any combination (`tests/test_engine.py`, `tests/test_compaction.py`) |
| Crash during `db.write(batch)` | All earlier acknowledged ops are present, plus a prefix (possibly empty) of the batch in flight | `test_crash_at_every_storage_call_keeps_acked_batches_and_a_prefix_of_the_next` |
| Power loss, `sync_every_write=False` | Recent writes may be lost, but what survives is a prefix of the writes, with no gaps | `test_power_loss_without_sync_keeps_a_prefix_with_no_gaps` |
| Storage corruption | Detected by CRC-32 checksums and reported as `CorruptionError`, never returned as data | Every-byte damage tests for WAL records and segments |
| I/O error (failed write or sync) | Never acknowledged. The store moves to a failed state; reads keep working, and reopening recovers. A failed sync is never retried. | Fault-injection tests |

**Not guaranteed:**
- hardware that ignores flush requests,
- network or FUSE filesystems,
- several processes using one directory (prevented with a lock file),
- multi-key transactions,
- thread safety (one thread at a time),
- Windows.

Details: [ADR 0005](docs/adr/0005-failure-model.md).

## Architecture

```mermaid
flowchart TD
    API["AtlasDB: put / get / delete / scan / snapshot"]
    API -->|1. append + sync| WAL["WAL (one file per memtable)"]
    API -->|2. insert| MEM["Memtable: all versions, sorted"]
    MEM -->|flush when full| L0["L0 segments (may overlap)"]
    L0 -->|compact all L0| L1["L1 (disjoint, sorted)"]
    L1 -->|compact one file| L2["L2 ... Ln (each level size_ratio x larger)"]
    MAN["MANIFEST: live segments, WAL number, next seqno"] -.->|commit point of every flush and compaction| L0
    MAN -.-> L1
    MAN -.-> L2
    subgraph storage["atlas.storage: the only code that touches files"]
      WAL
      L0
      L1
      L2
      MAN
    end
```

- **Write:** validate the key and value, assign a seqno, append to the WAL (and sync it), insert into the memtable, acknowledge.
- **Read:** memtable, then L0 newest-first, then one file per level. In each segment: key range check, then the Bloom filter, then the sparse index, then one data block. The first version found wins; a tombstone means absent.
- **Flush:** start a new WAL, write the memtable to an L0 segment (synced), publish the manifest, delete the old WAL.
- **Publish:** write `MANIFEST.tmp`, sync it, sync the directory, rename it over `MANIFEST`, sync the directory again.
- **Recovery:** load the manifest, delete orphan files, replay newer WALs (a torn tail ends the replay), flush them, publish.
- **Compaction:** k-way merge that keeps the newest version visible to each live snapshot. A tombstone is dropped once nothing older can exist below it.

### Modules

| Module | Role |
|---|---|
| `api.py` | The `KVStore` contract and key/value validation |
| `engine.py` | `AtlasDB`: lifecycle, write and read paths, flush, recovery, snapshots, stats |
| `memtable.py` | Sorted in-memory versions |
| `wal.py`, `codec.py` | WAL file format, record framing (CRC-32 and length), entry encoding |
| `segment.py`, `bloom.py` | Segment files: data blocks, sparse index, Bloom filter, footer |
| `manifest.py` | Atomic publication of the live file set |
| `compaction.py` | Picking compactions, keep and drop rules |
| `storage.py` | `OsStorage` (real files) and `SimStorage` (in memory: simulates power loss, injects faults) |
| `reference.py` | A dict-based oracle that every test compares against |

## Running the tests

Requires Python 3.11 or newer.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest -m "not crash"                    # fast suite (about 30 s)
pytest                                   # plus real SIGKILL crash tests
ATLAS_CRASH_TRIALS=500 pytest -m crash   # longer crash soak (runs nightly in CI)
```

## Benchmarks and demo

```bash
python bench/bench.py              # one policy changed per row; prints a Markdown table
python examples/crash_demo.py      # SIGKILL a writer 5 times, reopen, verify; compaction trace
```

Results and what they mean: [docs/benchmarks.md](docs/benchmarks.md). For example:
- Bloom filters make lookups of absent keys about 11× faster.
- Without compaction, an absent-key lookup checks 56 files instead of 1.6.
- Syncing every write costs about 70× in write throughput. Batches of 100 (`WriteBatch`) win back 43× of it with the same guarantee.

## Documentation

- [docs/vocabulary.md](docs/vocabulary.md): glossary.
- [docs/adr/](docs/adr/): architecture decision records. [docs/decisions/](docs/decisions/): the decision register.
- [docs/failure-report.md](docs/failure-report.md): the bugs the test suite found, and how.
- [CHANGELOG.md](CHANGELOG.md)

## Known limitations

- **Compaction runs synchronously inside `put()`.** Background compaction (Phase 8) was deliberately not built: a correct single-threaded engine was the priority.
- **No block cache.** Reads rely on the OS page cache.
- **Group commit is explicit.** One sync per `WriteBatch`. Single `put` calls still sync one by one, because there are no concurrent writers to batch automatically.
- **No format migrations.** The WAL, segment and manifest formats are each at version 1, and any other version is rejected.

## License

MIT. See [LICENSE](LICENSE).
