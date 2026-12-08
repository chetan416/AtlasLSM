# ADR 0002: Write-ahead log format, sync policy and tail handling

- **Status:** Accepted
- **Date:** 2026-12-08
- **Deciders:** Project owner

## Context

The memtable lives in process memory and is lost on any crash. To keep acknowledged
writes (ADR 0001), every mutation is first appended to a write-ahead log (WAL), which is
replayed on open to rebuild the memtable.

A crash can happen at any byte during an append, so the log must let recovery decide,
without guessing, where valid data ends. There are two kinds of crash to consider:

- **Process crash** (e.g. `SIGKILL`): data already handed to the kernel survives in the
  page cache.
- **Power loss / OS crash:** only data forced to stable storage survives.

The development platform is macOS, where `fsync()` does not flush the drive's write
cache.

## Decision

### Record format

All integers are little-endian.

```
frame   = | crc32 (u32) | length (u32) | payload (length bytes) |
payload = | seqno (u64) | kind (u8) | key_len (u32) | key | val_len (u32) | value |
```

- `kind` is `1 = PUT`, `2 = DELETE`. A DELETE carries an empty value (a tombstone).
- The CRC-32 (`zlib.crc32`) covers **both the length field and the payload**, so a
  corrupted length is detected instead of silently mis-framing the rest of the file.
- The maximum payload is 32 MiB (`MAX_PAYLOAD`). A larger length field is treated as
  corruption.
- Encoding and decoding live in `atlas/codec.py` as pure functions with no I/O. File
  handling lives in `atlas/wal.py`.

### Writing

- The file is opened with `os.open(O_WRONLY | O_CREAT | O_APPEND)` and written with raw
  `os.write`, with no user-space buffer. Once `append()` returns, the record is in the
  kernel, so it survives a process crash.
- `os.write` may write fewer bytes than requested. The writer loops until the whole frame
  is written.
- **Default sync policy: sync on every write.** `append()` forces the record to stable
  storage before returning, so it also survives power loss. With
  `sync_every_write=False`, records survive a process crash but may be lost on power
  loss.
- Syncing goes through a single helper, `fileio.durable_sync(fd)`. On macOS it uses
  `fcntl(fd, F_FULLFSYNC)`, falling back to `os.fsync` if the filesystem does not
  support it. Elsewhere it uses `os.fsync`.
- **Poisoning:** if any write or sync raises, the writer marks itself failed and refuses
  all further appends with `WalWriterError`. The database must be reopened and recovered.
  This prevents valid records from being appended after a partial record, where replay
  could never reach them.

### Reading and tail policy

`read_wal(path)` reads the whole file into memory and parses frames from the start. It
stops at the first frame that is not valid and returns the entries before that frame,
`valid_bytes` (the offset just past the last good record), and a status:

<table>
  <thead>
    <tr>
      <th>Status</th>
      <th>Meaning</th>
      <th>Interpretation</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td><code>CLEAN</code></td>
      <td>The file ends exactly on a record boundary.</td>
      <td>Normal.</td>
    </tr>
    <tr>
      <td><code>TORN</code></td>
      <td>The file ends partway through a record.</td>
      <td>Normal after a crash during an append. The partial record was never acknowledged, so dropping it loses nothing that was promised.</td>
    </tr>
    <tr>
      <td><code>CORRUPT</code></td>
      <td>A complete record fails its CRC or decoding.</td>
      <td>Storage damage or a bug. Must be reported, never silently ignored.</td>
    </tr>
  </tbody>
</table>

**Recovery rule:** before appending to an existing WAL, recovery truncates it to
`valid_bytes` with `truncate_wal()`, which also syncs the truncation.

## Consequences

- No acknowledged record can be lost to a torn append: the torn record is always the
  last one, and it was never acknowledged.
- Sync-on-every-write limits write throughput to the device's flush rate. Batched or
  group commit can be added later as a new sync mode, recorded in a new ADR.
- Reading the whole WAL into memory is acceptable because a WAL is only about as large as
  one memtable. This would not be acceptable for SSTables.
- **Known limitation:** if a bit flip turns a length field into a value that runs past
  the end of the file, the reader reports `TORN` rather than `CORRUPT`, because the two
  cases look identical from the bytes alone.
- **Unverified assumption:** the set of error codes treated as "`F_FULLFSYNC`
  unsupported" (`ENOTTY`, `ENOTSUP`, `EINVAL`) is assumed, not confirmed against Apple
  documentation.

## Alternatives considered

- **Buffered Python file objects (`open(..., "ab")`).** Rejected: an acknowledged record
  could still be sitting in the process's buffer when it is killed.
- **CRC over the payload only.** Rejected: a damaged length field would go undetected.
- **Skipping a corrupt record and continuing.** Rejected: without a reliable framing
  boundary, the bytes after the damage cannot be trusted.
- **Plain `os.fsync` on macOS.** Rejected: it does not guarantee the data reaches stable
  storage.

## Verification

- `tests/test_codec.py`: entry round-trip (property-based), every truncated payload is
  rejected, frame sequencing.
- `tests/test_wal.py`: torn tail at every byte offset, every single-bit flip yields only
  a clean prefix, truncate-then-append repair, writer poisoning after a partial write,
  closed-writer behaviour.