# Vocabulary

The terms used in Atlas's code, specs and ADRs. Where Atlas has made a specific choice,
the entry says so and links the ADR.

## Contract and correctness

**Acknowledged write.** A `put` or `delete` whose call has returned without an error.
Atlas promises that an acknowledged write survives a crash. Exactly which kinds of crash
depends on the sync policy (see *durable* and ADR 0002).

**Crash ambiguity.** If a crash happens before the client gets a reply, the client
cannot know whether the write took effect. After recovery the write may be present or
absent; both are correct. Only acknowledged writes must be present (ADR 0003).

**Oracle.** A simple model that is obviously correct (in Atlas, a dict in
`atlas.reference`). Tests run the same operations on the oracle and the real engine and
require identical answers.

**Property test.** A test that generates many random inputs (with `hypothesis`) and
checks that a rule holds for all of them, for example "the engine agrees with the oracle
after any sequence of operations".

**Invariant.** A statement that must be true at every observable point, for example
"files in L1 never overlap in key range".

## Durability

**Page cache.** The kernel's in-memory copy of file data. After `write()` returns, data
is in the page cache: it survives a process crash but not power loss.

**Durable.** Stored so that it survives power loss. Requires forcing the data to stable
storage: `fsync()` on Linux, `fcntl(F_FULLFSYNC)` on macOS (where plain `fsync` does not
flush the drive's cache). Atlas does this in `fileio.durable_sync`.

**Directory sync.** Creating, renaming or deleting a file changes the directory, not the
file. To make that change durable, the directory itself must be synced.

**Atomic rename.** On POSIX, `rename(tmp, final)` replaces `final` in one step: a reader
sees the old file or the new one, never a mix. The standard way to publish a new file
safely: write to a temporary name, sync it, rename, then sync the directory.

**Process crash vs. power loss.** A process crash (for example `SIGKILL`) loses only
memory inside the process. Power loss or an OS crash also loses the page cache.

## Write path

**Write-ahead log (WAL).** An append-only file that records every mutation *before* it is
applied in memory, so it can be replayed after a crash. Format: ADR 0002.

**Record / frame.** One WAL entry on disk: a CRC-32 checksum, a length, then the payload
(sequence number, kind, key, value).

**Checksum (CRC-32).** A 32-bit value computed from the record's bytes. If the bytes
change, the checksum almost certainly no longer matches, which reveals corruption.

**Torn tail.** A record that was only partly written when the process crashed. It is
always the last record in the file and was never acknowledged, so recovery drops it.

**Corruption.** A *complete* record that fails its checksum or cannot be decoded. Unlike
a torn tail, this signals damage or a bug and must be reported, never silently skipped.

**Sequence number (seqno).** A number that increases with every mutation. It orders
versions of the same key (the higher seqno wins), and is what snapshots are defined by.
Must never be reused, even across restarts.

**Memtable.** The in-memory sorted structure that holds recent writes. It is fast to
update and read but lost on crash, which is why the WAL exists.

**Flush.** Writing a full memtable out to disk as a new segment, after which the WAL that
protected it can be deleted.

## On-disk structure

**Segment (SSTable).** An immutable file of key-sorted entries, written once by a flush
or a compaction and never modified. Holds data blocks, an index and a footer.

**Sparse index.** An index that stores the first key of each data block rather than every
key. A lookup finds the right block, then searches inside it.

**Bloom filter.** A compact bit array per segment that answers "is this key possibly
here?". It can give false positives but never false negatives, so a "no" lets a read
skip the segment entirely.

**Footer.** A fixed-size block at the end of a segment that says where the index and the
Bloom filter are, plus a checksum and a format marker.

**Manifest.** The authoritative record of which segments are live, in which level, and
the next sequence number. Any file not listed in the manifest is not part of the
database.

**Live set.** The set of segments the manifest currently lists. Changing it (after a
flush or compaction) must be atomic and durable.

**Orphan file.** A file in the data directory that the manifest does not reference,
typically left by a crash in the middle of a flush or compaction. Deleted at open.

## Deletes and compaction

**Tombstone.** A record that says "this key is deleted" (WAL kind `DELETE`). A delete
cannot remove older versions that are already in immutable segments, so it writes a
tombstone that hides them during reads.

**Resurrection.** A bug where a deleted key reappears because its tombstone was discarded
while an older value still existed somewhere below it.

**Compaction.** Merging several segments into new ones, keeping only the newest visible
version of each key and dropping overwritten values (and tombstones, when safe). Keeps
reads fast and disk usage bounded.

**Level (L0, L1, …).** Segments are arranged in levels. L0 holds fresh flushes, which can
overlap in key range. From L1 down, segments in the same level never overlap, and each
level is larger than the one above it by a fixed ratio (leveled compaction).

**Write amplification.** Bytes written to disk divided by bytes the user wrote. Each
time compaction rewrites data, it adds to this.

**Space amplification.** Bytes used on disk divided by the size of the live data.
Overwritten values and tombstones that are not yet compacted away add to it.

## Reads

**Read merge.** A read checks the memtable first, then segments from newest to oldest;
the first version found wins (a tombstone means "absent").

**Snapshot.** A consistent read view fixed at one sequence number. Reads through it
ignore every later write. Old versions a live snapshot can still see must not be
compacted away.

## Testing

**Fault injection.** Replacing the real file operations with versions that fail on
purpose (a failed write, a short write, a failed sync) to test error handling. Atlas's
plan makes a `storage` module the only code that touches the filesystem, so it is the one
seam where faults are injected. (Not built yet: today `wal.py` replaces `os.write`
directly.)

**Crash harness.** A test that runs a workload in a child process, kills it with
`SIGKILL` at a random moment, then checks the files left on disk (ADR 0003).

**Poisoning.** After a write or sync fails, the WAL writer refuses all further writes
until the database is reopened and recovered (ADR 0002).
