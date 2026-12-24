# Benchmarks

Produced by `python bench/bench.py --out docs/benchmarks.md`, then annotated by hand.
Each row changes **one** policy from the baseline. Keys are 15 bytes and values 100
bytes. 100,000 keys are inserted in random order, about 12 MB. Sizes are scaled down
(256 KiB memtable, 1 MiB L1) so the data spreads over several levels.

- *files/get* counts segments whose key range contains the key.
- *blocks/get* counts data blocks actually read.
- Absent keys fall **between** stored keys, so only the Bloom filter can skip a file.

## Environment

- OS: Darwin 27.2.0 (arm64)
- CPU: Apple M4
- Python: CPython 3.12.1
- Temp directory: /var/folders/jq/kxtgq4_93vvffh1zts3tl5vw0000gn/T
- Seed: 42

## Results

| config | n | write ops/s | write p99 us | get hit ops/s | get miss ops/s | files/get hit | blocks/get hit | files/get miss | blocks/get miss | scan keys/s | files per level | write amp | space amp |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|
| baseline | 100000 | 19,366 | 8 | 30,158 | 294,814 | 1.54 | 1.00 | 1.61 | 0.01 | 873,201 | [0, 4, 39, 10, 0, 0, 0] | 8.19 | 1.20 |
| no bloom filter | 100000 | 21,168 | 8 | 26,451 | 25,606 | 1.54 | 1.54 | 1.61 | 1.61 | 912,510 | [0, 4, 40, 9, 0, 0, 0] | 8.09 | 1.19 |
| level ratio 4 | 100000 | 19,076 | 18 | 35,253 | 238,760 | 1.88 | 1.01 | 2.23 | 0.02 | 901,283 | [0, 4, 15, 34, 0, 0, 0] | 7.45 | 1.20 |
| no compaction | 100000 | 67,693 | 9 | 17,086 | 14,883 | 28.53 | 1.22 | 55.93 | 0.44 | 866,535 | [56, 0, 0, 0, 0, 0, 0] | 1.20 | 1.20 |
| sync every write | 3000 | 316 | 4,715 | 46,668 | 498,855 | 0.60 | 0.60 | 1.00 | 0.01 | 1,335,609 | [1, 0, 0, 0, 0, 0, 0] | 0.72 | 0.72 |

## What the numbers show

- **Bloom filters.** For absent keys, block reads per lookup drop from 1.61 to 0.01, and
  throughput rises about 11.5×, from 25.6k to 295k ops/s. Present keys gain less (26k to
  30k ops/s), because the filter only skips the files *above* the one holding the key.
  The cost is about 10 bits per key in each segment.
- **Compaction.** Without it, every flush adds an L0 file that may overlap all the
  others. A lookup for an absent key then checks 56 files instead of 1.6, and
  throughput is 15k instead of 295k ops/s. The price is write amplification: 8.2× vs.
  1.2×. Writes are also about 3.5× slower, because compaction runs inside `put()`
  (background compaction, Phase 8, was deliberately not built).
- **Level size ratio 4 vs. 10.** The smaller ratio means more levels for the same data.
  Write amplification is a little lower here (7.5 vs. 8.2) and lookups check more files
  (2.2 vs. 1.6). With only 12 MB of data the tree is too shallow for the ratio's usual
  effect on write amplification to show, so this row should not be generalized.
- **Sync every write.** `F_FULLFSYNC` on every write limits throughput to about 300
  writes/s, with a p99 of 4.7 ms, roughly 60× slower than the baseline. This is the
  price of the power-loss guarantee (ADR 0005, F2), and the reason group commit is the
  usual next step. Its read columns come from a store that is almost all memtable
  (3,000 keys), so they are not comparable with the other rows.

## Caveats

- **Single runs, one machine, no warm-up or repetition.** Differences of less than about
  20% between rows are within noise.
- **Write amplification counts segment bytes** (flushes and compactions) divided by user
  bytes. WAL bytes are not included. It is below 1 for the sync row because most of that
  data was still in the memtable.
- **Space amplification is about 1.2 in every row.** Every key is written once, so
  there is nothing to collect. Its effect under overwrites and deletes is covered by
  `tests/test_compaction.py`.
- **Reads go through the OS page cache.** There is no block cache in Atlas.
