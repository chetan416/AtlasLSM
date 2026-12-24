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

| config | n | write ops/s | write p99 us (per call) | get hit ops/s | get miss ops/s | files/get hit | blocks/get hit | files/get miss | blocks/get miss | scan keys/s | files per level | write amp | space amp |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|
| baseline | 100000 | 18,889 | 7 | 36,554 | 294,632 | 1.54 | 1.00 | 1.61 | 0.01 | 828,997 | [0, 4, 39, 10, 0, 0, 0] | 8.19 | 1.20 |
| no bloom filter | 100000 | 21,440 | 20 | 25,887 | 24,745 | 1.54 | 1.54 | 1.61 | 1.61 | 905,153 | [0, 4, 40, 9, 0, 0, 0] | 8.09 | 1.19 |
| level ratio 4 | 100000 | 19,822 | 10 | 35,425 | 237,475 | 1.88 | 1.01 | 2.23 | 0.02 | 892,975 | [0, 4, 15, 34, 0, 0, 0] | 7.45 | 1.20 |
| no compaction | 100000 | 69,839 | 8 | 17,028 | 14,971 | 28.53 | 1.22 | 55.93 | 0.44 | 842,614 | [56, 0, 0, 0, 0, 0, 0] | 1.20 | 1.20 |
| sync every write | 3000 | 258 | 5,326 | 43,327 | 490,728 | 0.60 | 0.60 | 1.00 | 0.01 | 1,302,578 | [1, 0, 0, 0, 0, 0, 0] | 0.72 | 0.72 |
| sync, batches of 10 | 30000 | 2,351 | 10,094 | 30,877 | 344,877 | 1.26 | 0.96 | 1.49 | 0.01 | 910,506 | [0, 4, 11, 0, 0, 0, 0] | 4.42 | 1.15 |
| sync, batches of 100 | 100000 | 11,147 | 269,349 | 26,652 | 132,306 | 4.40 | 1.03 | 4.66 | 0.04 | 847,193 | [3, 4, 39, 6, 0, 0, 0] | 7.45 | 1.19 |

## What the numbers show

- **Bloom filters.** For absent keys, block reads per lookup drop from 1.61 to 0.01, and
  throughput rises about 12×, from 24.7k to 295k ops/s. Present keys gain less (26k to
  30k ops/s), because the filter only skips the files *above* the one holding the key.
  The cost is about 10 bits per key in each segment.
- **Compaction.** Without it, every flush adds an L0 file that may overlap all the
  others. A lookup for an absent key then checks 56 files instead of 1.6, and
  throughput is 15k instead of 295k ops/s. The price is write amplification: 8.2× vs.
  1.2×. Writes are also about 3.7× slower, because compaction runs inside `put()`
  (background compaction, Phase 8, was deliberately not built).
- **Level size ratio 4 vs. 10.** The smaller ratio means more levels for the same data.
  Write amplification is a little lower here (7.5 vs. 8.2) and lookups check more files
  (2.2 vs. 1.6). With only 12 MB of data the tree is too shallow for the ratio's usual
  effect on write amplification to show, so this row should not be generalized.
- **Sync every write.** `F_FULLFSYNC` on every write limits throughput to about 260
  writes/s, with a p99 of 5.3 ms, roughly 70× slower than the baseline. This is the
  price of the power-loss guarantee (ADR 0005, F2). Its read columns come from a store
  that is almost all memtable (3,000 keys), so they are not comparable with the other
  rows.
- **Group commit (`WriteBatch`).** One WAL append and one sync per batch keeps the same
  guarantee for every acknowledged op. Batches of 10 reach about 2,350 writes/s (9×);
  batches of 100 reach about 11,150 writes/s, 43× sync-every-write and about 60% of the
  baseline, which doesn't sync at all. The per-call p99 for batches of 100 (269 ms) is a
  whole batch, and includes compaction pauses: compaction still runs inside the write
  path.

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
