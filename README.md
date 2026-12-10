# Atlas LSM

Atlas is an embedded, ordered key-value store built on a log-structured merge tree
(LSM tree), written in Python as a learning and portfolio project. Its central promise:
**a write that has been acknowledged is never lost, even if the process is killed at any
moment.** Every claim like that is backed by a test.

## Status

Early development. What exists today:

- The public API contract (`atlas.api.KVStore`) and an in-memory reference oracle.
- The write-ahead log: record format, writer and reader with torn-tail detection.
- A crash harness that kills a writer process with `SIGKILL` and checks that no
  acknowledged write was lost.

There is no storage engine yet. The phases still ahead are recovery, segment files and a
manifest, Bloom filters, compaction and snapshots.

## Running the tests

Requires Python 3.11 or newer.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest -m "not crash"                    # fast tests
pytest                                   # everything, including crash tests
ATLAS_CRASH_TRIALS=500 pytest -m crash   # longer crash soak
```

## Documentation

- [`docs/vocabulary.md`](docs/vocabulary.md): glossary of the terms used throughout.
- [`docs/adr/`](docs/adr/): architecture decision records.
- [`CHANGELOG.md`](CHANGELOG.md): changes per release.

## License

MIT. See [LICENSE](LICENSE).
