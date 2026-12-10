# ADR 0005: Failure model

- **Status:** Accepted
- **Date:** 2026-12-10
- **Deciders:** Project owner
- **Closes:** D2

## Context

"Atlas never loses an acknowledged write" is only a real promise once it says *which
failures* it survives, *what it assumes* about the layers below, and *how each claim is
proven*. A failure model that claims more than the tests can show is a liability: it
reads as a guarantee but is only a hope.

This ADR decides which failures are in scope. It does not decide the sync policy
options (D5), recovery from mid-log corruption (D7) or the I/O error policy (D8). It
states what those decisions must achieve.

## Decision

### Failures Atlas must survive

**F1. Process crash.** The process stops at any instruction: `SIGKILL`, an out-of-memory
kill, an unhandled exception, `os._exit`. Memory inside the process is lost. Everything
already handed to the kernel with `write()` survives in the page cache.

> Guarantee: every acknowledged write is present after reopening, under **every** sync
> policy.

**F2. Power loss or OS crash.** The machine stops. Data that was not forced to stable
storage may be lost, and a write in progress may be partly on disk (a torn write).

> Guarantee: every acknowledged write is present after reopening, **when the write was
> made under a sync policy that syncs before acknowledging** (the default, as decided in
> ADR 0002). Writes acknowledged under a non-syncing policy may be lost, and D5 must
> say so in the API documentation.

After either failure the store must also:

- open without manual intervention (a torn tail is expected and repaired, ADR 0002),
- never return a value that was never written, or a version older than one already
  acknowledged and not overwritten since,
- never reuse a sequence number.

### Failures Atlas must detect but cannot repair

**F3. Storage corruption.** Bytes on disk change after being written (media errors, bit
rot, a bug). Checksums must detect it whenever the damaged data is read. The store
reports `CorruptionError` and never returns the wrong data silently. It does **not**
promise to recover the lost data: there is no replication or redundancy. What the store
does next (refuse to open, or open read-only) is decided by D7.

**F4. I/O errors.** A write, sync or read call fails (`EIO`, `ENOSPC`). The store must
never acknowledge a write whose write or sync failed. After a failed **sync** it must not
retry the sync and then treat the data as durable: on Linux a failed `fsync` can drop the
dirty pages and clear the error, so a second `fsync` may report success for data that is
gone. This is why the WAL writer poisons itself (ADR 0002). The engine-level policy is
decided by D8.

### Out of scope

- **Hardware that ignores sync requests.** A drive or virtual disk that reports a flush
  as done without persisting it defeats any software. Atlas assumes `F_FULLFSYNC` on
  macOS and `fsync` on Linux mean what they document.
- **Filesystems outside ADR 0004** (network, FUSE, cloud-synced folders).
- **Several processes using one database** (ADR 0001).
- **Malicious changes to the files.** CRC-32 detects accidents, not attackers.
- **Errors in the filesystem's own metadata** that the OS does not report.

### Assumptions about the platform

Each assumption is listed so that a later design (WAL rotation, manifest, compaction)
can cite exactly what it depends on.

- **A1.** After `durable_sync(fd)` returns, the file's data written before the call
  survives power loss.
- **A2.** Writes that were not synced may be lost or partly persisted after power loss,
  in any combination. Atlas must not depend on their order.
- **A3.** `rename()` within one directory is atomic: after any crash, the target name
  refers to the old file or the new one.
- **A4.** A newly created, renamed or deleted directory entry is durable only after the
  directory is synced (`fileio.sync_dir`).
- **A5.** A file truncated with `ftruncate` and then synced keeps the new length after
  power loss.

### How each claim is proven

<table>
  <thead>
    <tr>
      <th>Claim</th>
      <th>Evidence</th>
      <th>Status</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td>F1: no acknowledged write lost to a process crash</td>
      <td>Real <code>SIGKILL</code> crash harness (ADR 0003), 25 trials per PR, 500 nightly.
        Must extend to the full engine, including flush and compaction.</td>
      <td>WAL only, today</td>
    </tr>
    <tr>
      <td>F2: no acknowledged, synced write lost to power loss</td>
      <td>Simulated power loss in the fault-injecting <code>storage</code>: it records
        every operation, and at a simulated crash keeps all synced data plus an
        arbitrary subset (including torn prefixes) of unsynced writes, following
        A1&ndash;A5. Recovery must then pass the same checks as F1.</td>
      <td>Not built (Phase 2&ndash;3)</td>
    </tr>
    <tr>
      <td>F2: the real system honours A1&ndash;A5</td>
      <td>Not provable in software tests. Relies on platform documentation; each
        assumption cites its source in the ADR that first depends on it.</td>
      <td>Assumed</td>
    </tr>
    <tr>
      <td>F3: corruption is detected, never returned</td>
      <td>Bit-flip tests on every byte of WAL records today, later on segments and the
        manifest.</td>
      <td>WAL tests missing (<code>tests/test_wal.py</code>)</td>
    </tr>
    <tr>
      <td>F4: no acknowledgement after a failed write or sync</td>
      <td>Fault-injecting storage fails the N-th write or sync. The test checks that the
        operation raised and that later operations follow D8.</td>
      <td>WAL writer only (poisoning)</td>
    </tr>
  </tbody>
</table>

## Consequences

- The `storage` module must be able to simulate power loss, not only fail calls. That
  shapes its interface in Phase 2: it has to track which bytes have been synced.
- The F2 guarantee is only as strong as A1&ndash;A5. Every later design that relies on
  them must say which ones.
- The `nosync` policy has a weaker guarantee (F1 only). That difference must be visible
  in the API, not only in this ADR.
- ADR 0003 refers to power-loss testing as "Phase 10". Under the current plan it happens
  in the fault-injecting storage (Phases 2–3), described here.

## Alternatives considered

- **Process crash only.** Simpler, and fully provable with the existing harness. Rejected
  because a storage engine whose default promise does not survive power loss is not
  credible, and the simulation is affordable once `storage` exists.
- **Real power-loss testing as the main method** (pulling the plug on a machine, or
  hard-resetting a VM). Rejected as the main method: slow, hard to automate in CI, and
  each trial finds a bug only by chance. Kept as an extra layer; see "Testing on real
  kernels and hardware".
- **Retrying a failed `fsync`.** Rejected; see F4.

## Testing on real kernels and hardware (planned)

The simulation proves correctness under A1&ndash;A5. These extra layers check the
assumptions against real systems. They are planned, not required by any phase's
Definition of Done:

1. **Real kernel and filesystem, recorded writes.** On Linux, run the workload on ext4
   over `dm-log-writes` (or LazyFS), then replay the recorded writes up to each flush
   point and check that recovery passes the F1/F2 checks. Tests the real kernel and
   filesystem, not the drive. Target: once segments and the manifest exist (Phase 4 or
   later). Needs Linux with root; whether it can run in CI is to be checked.
2. **Physical power cut, as a demonstration.** A battery-less Linux machine with an SSD
   runs the workload and sends each ack over the network to another machine. A
   controllable plug cuts power at random. After reboot, check every remote ack against
   the recovered store. Tests the whole stack including the drive. Target: the Phase 9
   demo.

## Review outcome

1. *Corrupted WAL that holds the only copy of acknowledged data:* left to D7 (Phase 3).
2. *Is simulated power loss acceptable as proof of F2?* Yes, accepted on 2026-12-10, with
   the real-system layers above as planned follow-ups.
