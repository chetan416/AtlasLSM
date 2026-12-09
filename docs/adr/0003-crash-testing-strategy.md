# ADR 0003: Crash testing strategy

- **Status:** Accepted
- **Date:** 2026-12-09
- **Deciders:** Project owner

## Context

ADR 0001 promises that an acknowledged write is never lost. ADR 0002 says how the WAL
keeps that promise. Unit tests can show that the reader handles a torn tail. They cannot
show that the real write path keeps no acknowledged data where a crash would destroy it,
such as a user-space buffer, a missing loop iteration, or an ack sent too early.

That needs real crashes: a process that is killed at an unpredictable moment, with the
result checked afterwards from the bytes on disk.

## Decision

### What is tested: process kill

`tests/test_crash.py` runs a **worker** in a child process
(`python -m atlas.testing.crash_worker <wal> <start_seqno> <mode>`). The worker appends
WAL entries in a loop. The test (parent) waits a random 2–10 ms, sends `SIGKILL`, and
checks the log.

- The worker has to be a separate process. A thread cannot be killed on its own, and a
  process cannot `SIGKILL` itself and then check the result.
- The signal is `SIGKILL`, not `SIGTERM`. `SIGTERM` can be caught, so buffers get
  flushed and `finally` blocks run, which makes it a clean shutdown and not a crash.
  `SIGKILL` cannot be caught. The test asserts `returncode == -SIGKILL` so that a worker
  that died some other way (an import error, an exception) is never mistaken for a crash.
- The worker lives in the package (`atlas.testing`) so the child can import it with
  `-m`, without `sys.path` tricks.

### What is not tested: power loss and OS crash

A process kill leaves the kernel page cache intact. These tests therefore prove that no
acknowledged data is held **inside the process**. They prove nothing about `fsync`,
`F_FULLFSYNC`, drive caches or power loss. That needs a different technique, planned for
Phase 10.

### Ack protocol

1. The worker prints `READY\n` once the writer is open. The parent does not start the
   timer before that, so it never kills an interpreter that is still starting up.
2. For each entry, the worker calls `append()`, and only after it returns, writes
   `"<seqno>\n"` to stdout and flushes.
3. The parent counts a line as an ack only if it ends in `\n`. A trailing partial line
   was cut by the kill and is treated as "not acknowledged".
4. Acks must be consecutive, starting at `start_seqno`.

The workload is deterministic (`expected_entry(seqno)`): a mix of PUTs with values of
0–299 bytes and a DELETE every 7th entry. The parent can therefore check every recovered
entry's contents, not just how many there are.

### Allowed outcomes

Let `n` be the last complete ack and `L` the number of valid entries in the log. The
test requires the following:

- **Not CORRUPT.** A kill must never produce a complete record that fails its CRC.
- **Every entry `i` equals `expected_entry(i)`.**
- **`L >= n`.** Otherwise an acknowledged write was lost. This is the property under
  test.
- **`L <= n + 1`.** The worker never starts append `n + 2` before acking `n + 1`, so more
  entries than that is impossible.

`L = n + 1` is **correct, not just tolerated**. The worker finished `append(n + 1)` and
died before acking it. The promise is "acked ⇒ durable", not "durable ⇒ acked". A client
whose request got no reply cannot know whether the write happened (crash ambiguity),
which is the same for every database and is why clients retry with idempotent
operations. Requiring `L == n` would mean the write and the ack happen atomically,
which no system can do.

### Test cases

- `test_kill_never_loses_acknowledged_writes`: `nosync` mode, `ATLAS_CRASH_TRIALS`
  trials (default 25).
- `test_kill_with_sync_enabled`: `sync` mode, 3 trials.
- `test_repeated_crash_and_recover_cycles`: 10 cycles of crash, check, truncate to
  `valid_bytes` (the ADR 0002 recovery rule), and resume from the next sequence number.
  Ends with a CLEAN log that holds exactly the expected entries.
- `test_harness_detects_a_buffered_writer`: see below.

### Harness self-test

A harness that never fails might simply be unable to see the bug. The worker's
`buffered` mode deliberately writes through a Python buffered file object, the design
ADR 0002 rejected. The self-test runs it 10 times and **requires** at least one failure.
In measurements the buffered writer was caught in about 15 of 20 trials, so the chance
of the self-test itself failing is around 10⁻⁶.

### Reproducibility

Each trial's random choices come from `random.Random(seed)`, where the seed is the trial
number. Process scheduling still varies between runs, so a failure is not guaranteed to
repeat, but no other randomness is added.

### Running

```bash
pytest -m "not crash"                    # fast edit loop
pytest                                   # everything
ATLAS_CRASH_TRIALS=500 pytest -m crash   # soak before committing WAL changes
```

## Consequences

- Any change that adds a user-space buffer to the WAL path, or acks before `append()`
  returns, fails the suite. Both were checked by introducing the bug on purpose:
  - `WalWriter` writing through `open(path, "ab")`: failed on the first trial
    (`log has 2900, last ack was 2915`).
  - Ack sent before `append()`: failed in 34 of 100 trials, always off by exactly one.
- The crash tests take a few seconds at the default trial count, and about 35 s at
  500 trials. The `crash` marker keeps them out of the fast loop.

### Known weaknesses

- **Kill timing is biased.** The parent does not read the pipe while it sleeps. If the
  64 KiB pipe buffer filled, the child would block in the ack write and be killed there
  more often. With the current 2–10 ms window the child sends at most about 1,500 acks
  (~7.5 KiB), so this does not happen yet. A longer window would trigger it. The fix is
  to drain stdout in a background thread.
- **The sleep range is a guess.** 2–10 ms may miss rare interleavings. The 500-trial soak
  partly makes up for it.
- **`sync` trials pass even if `durable_sync` did nothing,** because a process kill does
  not need a sync. Only power-loss simulation (Phase 10) can catch that.
- **Process kill never tears a record.** In 200 `nosync` trials the log always ended
  CLEAN. Each record goes to the kernel in one small `write()`, and a signal cannot stop
  a regular-file write halfway. So the repeated-crash test truncates logs that never
  contain a real torn record. Torn-tail recovery has to be covered by unit tests that
  cut the file at every byte offset, or by power-loss simulation.
- **Partial-ack handling is effectively untested.** Each ack is one `write()` of a few
  bytes to a pipe, and writes up to `PIPE_BUF` (512 bytes on macOS) are atomic. In 500
  trials no partial line was ever seen, and counting partial lines as acks caused no
  failures over 500 trials. The rule stays because it is correct and would matter for
  larger or multi-syscall acks. If it ever triggered, a cut line such as `"12"` from
  `"123\n"` would show up as an "acks out of order" failure, not as lost data.

## Alternatives considered

- **Threads instead of processes.** Rejected: a thread cannot be killed abruptly, and its
  writes share the parent's process state, so nothing is really lost.
- **`SIGTERM` or `os._exit`.** Rejected: `SIGTERM` allows cleanup. `os._exit` happens at a
  point the code chooses, not at a random instruction.
- **Fault injection only (replacing `os.write`).** Kept as a complement for error paths
  (ADR 0002 poisoning), but it cannot show what survives a real kill.

## Verification

- `tests/test_crash.py`, run with `ATLAS_CRASH_TRIALS=500`: 505 passed.
- The deliberate breakages above were each confirmed to fail, then reverted.
