"""AtlasDB: the LSM storage engine.

Write path:  validate -> seqno -> WAL append (+sync) -> memtable -> return (= ack)
Read path:   memtable -> L0 newest-first -> L1..Ln (one file per level, by key range)
Flush:       new WAL -> memtable to L0 segment (synced) -> publish manifest -> drop old WAL
Recovery:    load manifest -> replay newer WALs -> flush them -> publish -> delete
             obsolete files. Old WALs are never appended to again, so a torn tail
             needs no repair: it is simply not replayed.

Failure policy: any I/O error in a write path moves the store to FAILED. Reads keep
working (everything in memory was acknowledged); writes raise DBFailedError until the
store is closed and reopened, which recovers from the files on disk. A failed sync is
never retried (ADR 0005, F4).
"""
from __future__ import annotations

import heapq
import os
import re
import weakref
from bisect import bisect_left
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from enum import Enum

from atlas import compaction, manifest
from atlas.api import CorruptionError, KVStore, StoreClosedError, validate_key, validate_value
from atlas.codec import Kind, WalEntry
from atlas.memtable import Memtable
from atlas.options import Options
from atlas.segment import SegmentMeta, SegmentReader, SegmentWriter, segment_name
from atlas.storage import OsStorage, Storage
from atlas.wal import TailStatus, WalWriter, read_wal

_FILE_RE = re.compile(r"^(\d{6,})\.(wal|seg)$")


# Every counter stats() reports, present even before it first changes.
_COUNTERS = (
    "user_bytes", "gets", "batches", "flushes", "bytes_flushed", "compactions", "compaction_bytes_read",
    "compaction_bytes_written", "files_deleted", "files_consulted", "bloom_checks",
    "bloom_negatives", "bloom_false_positives", "blocks_read", "bytes_read",
)


def wal_name(number: int) -> str:
    return f"{number:06d}.wal"


class DBFailedError(RuntimeError):
    """An earlier I/O error left the store unable to accept writes. Close and reopen it."""


class State(Enum):
    OPEN = "open"
    FAILED = "failed"
    CLOSED = "closed"


@dataclass(frozen=True)
class Version:
    """An immutable view of the live segments. Level 0 is oldest-first."""

    levels: tuple[tuple[SegmentReader, ...], ...]

    def metas(self) -> tuple[tuple[SegmentMeta, ...], ...]:
        return tuple(tuple(r.meta for r in level) for level in self.levels)

    def files(self) -> list[SegmentReader]:
        return [r for level in self.levels for r in level]


def merge_entries(sources: list[Iterator[WalEntry]]) -> Iterator[WalEntry]:
    """K-way merge in (key asc, seqno desc) order."""
    return heapq.merge(*sources, key=lambda e: (e.key, -e.seqno))


class WriteBatch:
    """Puts and deletes applied together by `AtlasDB.write()`, with a single WAL sync.

    Durable together, not atomic: once `write()` returns, every op is acknowledged. If the
    process or machine crashes *during* `write()`, a prefix of the batch (possibly empty)
    may survive. Ops are validated when added, so a bad key never reaches the store.
    """

    def __init__(self) -> None:
        self._ops: list[tuple[Kind, bytes, bytes]] = []

    def put(self, key: bytes, value: bytes) -> WriteBatch:
        self._ops.append((Kind.PUT, validate_key(key), validate_value(value)))
        return self

    def delete(self, key: bytes) -> WriteBatch:
        self._ops.append((Kind.DELETE, validate_key(key), b""))
        return self

    def __len__(self) -> int:
        return len(self._ops)


class Snapshot:
    """A consistent read view at one point in time.

    Reads through a snapshot ignore every later write, flush and compaction. Compaction
    keeps the versions a live snapshot can see, so release snapshots when done (or use
    `with db.snapshot() as snap:`); a forgotten snapshot is released when it is garbage
    collected. A snapshot does not survive closing the store.
    """

    def __init__(self, db: AtlasDB, seqno: int) -> None:
        self._db = db
        self.seqno = seqno
        self._release = weakref.finalize(self, db._release_snapshot, seqno)

    def _check(self) -> None:
        if not self._release.alive:
            raise ValueError("snapshot has been released")
        self._db._check_open()

    def get(self, key: bytes) -> bytes | None:
        self._check()
        return self._db._get(validate_key(key), self.seqno)

    def scan(self, start: bytes | None = None, end: bytes | None = None) -> Iterator[tuple[bytes, bytes]]:
        self._check()
        return self._db._checked_scan(start, end, self.seqno)

    def release(self) -> None:
        self._release()  # idempotent

    @property
    def released(self) -> bool:
        return not self._release.alive

    def __enter__(self) -> Snapshot:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.release()


class AtlasDB(KVStore):
    def __init__(self, where: str | os.PathLike[str] | Storage, options: Options | None = None) -> None:
        self.options = options or Options()
        self._storage = where if isinstance(where, Storage) else OsStorage(where, create=True)
        self.metrics: Counter[str] = Counter()
        self._state = State.CLOSED
        self._failure: BaseException | None = None
        self._compact_pointers: dict[int, bytes] = {}
        self._snapshots: Counter[int] = Counter()  # seqno -> number of live snapshots
        self._storage.lock()
        try:
            self._recover()
        except BaseException:
            self._storage.unlock()
            raise
        self._state = State.OPEN

    # ------------------------------------------------------------------ recovery

    def _recover(self) -> None:
        st = self._storage
        state = manifest.load(st) or manifest.ManifestState()
        levels = list(state.levels) + [()] * (self.options.max_levels - len(state.levels))
        self._version = Version(
            tuple(tuple(SegmentReader(st, m.number, self.metrics) for m in level) for level in levels)
        )
        on_disk = [(int(m[1]), m[2], name) for name in st.list() if (m := _FILE_RE.match(name))]
        # Files created after the last manifest publish may already use numbers above
        # next_file; never hand those numbers out again.
        self._next_file = max([state.next_file] + [n + 1 for n, _, _ in on_disk])
        self._last_seqno = state.last_seqno

        memtable = Memtable()
        wals = sorted(n for n, kind, _ in on_disk if kind == "wal" and n >= state.log_number)
        stopped = False
        for n in wals:
            result = read_wal(st, wal_name(n))
            if result.status is TailStatus.CORRUPT:
                raise CorruptionError(
                    f"{wal_name(n)}: damaged record at offset {result.valid_bytes}; "
                    "refusing to open (acknowledged data may be in or after it)"
                )
            for entry in result.entries:
                if stopped:
                    # Never replayed, but its seqno must still never be reused.
                    self._last_seqno = max(self._last_seqno, entry.seqno)
                    continue
                if entry.seqno <= self._last_seqno:
                    raise CorruptionError(f"{wal_name(n)}: seqno {entry.seqno} out of order")
                memtable.add(entry)
                self._last_seqno = entry.seqno
            if result.status is TailStatus.TORN:
                stopped = True  # keep the log a prefix: nothing after a torn record

        new_log = self._alloc_file()
        new_l0 = self._version.levels[0]
        if len(memtable):
            new_l0 = new_l0 + (self._write_segment(memtable.entries()),)
        self._publish(Version((new_l0,) + self._version.levels[1:]), new_log)
        self._delete_obsolete()
        self._wal = WalWriter(st, wal_name(self._log_number), sync_every_write=self.options.sync_every_write)
        self._memtable = Memtable()

    def _delete_obsolete(self) -> None:
        live = {r.number for r in self._version.files()}
        for name in self._storage.list():
            m = _FILE_RE.match(name)
            obsolete = name == manifest.MANIFEST_TMP or (
                m is not None
                and (
                    (m[2] == "seg" and int(m[1]) not in live)
                    or (m[2] == "wal" and int(m[1]) < self._log_number)
                )
            )
            if obsolete:
                self._storage.remove(name)  # open readers keep working (unlink semantics)
                self.metrics["files_deleted"] += 1

    # ------------------------------------------------------------------ helpers

    def _alloc_file(self) -> int:
        n = self._next_file
        self._next_file += 1
        return n

    def _publish(self, version: Version, log_number: int) -> None:
        """Commit point: make `version` the live set. Memory is updated only on success."""
        manifest.publish(
            self._storage,
            manifest.ManifestState(self._next_file, self._last_seqno, log_number, version.metas()),
        )
        self._version, self._log_number = version, log_number

    def _new_writer(self) -> SegmentWriter:
        return SegmentWriter(
            self._storage, self._alloc_file(),
            block_bytes=self.options.block_bytes,
            bloom_bits_per_key=self.options.bloom_bits_per_key,
        )

    def _finish_writer(self, writer: SegmentWriter) -> SegmentReader:
        meta = writer.finish()
        return SegmentReader(self._storage, meta.number, self.metrics)

    def _write_segment(self, entries: Iterator[WalEntry]) -> SegmentReader:
        writer = self._new_writer()
        try:
            for entry in entries:
                writer.add(entry)
            reader = self._finish_writer(writer)
        except BaseException:
            writer.abandon()
            raise
        self.metrics["bytes_flushed"] += reader.size
        return reader

    def _check_open(self) -> None:
        if self._state is State.CLOSED:
            raise StoreClosedError("store is closed")

    def _check_writable(self) -> None:
        self._check_open()
        if self._state is State.FAILED:
            raise DBFailedError("store failed after an I/O error; close and reopen it") from self._failure

    def _fail(self, exc: BaseException) -> None:
        self._state = State.FAILED
        self._failure = exc

    # ------------------------------------------------------------------ writes

    def put(self, key: bytes, value: bytes) -> None:
        self._write(Kind.PUT, validate_key(key), validate_value(value))

    def delete(self, key: bytes) -> None:
        self._write(Kind.DELETE, validate_key(key), b"")

    def _write(self, kind: Kind, key: bytes, value: bytes) -> None:
        self._check_writable()
        if self._memtable.approximate_bytes >= self.options.memtable_bytes:
            self.flush()  # before the write, so a flush failure never hides an ack
        entry = WalEntry(self._last_seqno + 1, kind, key, value)
        try:
            self._wal.append(entry)
        except BaseException as exc:
            self._fail(exc)
            raise
        self._memtable.add(entry)
        self._last_seqno = entry.seqno
        self.metrics["user_bytes"] += len(key) + len(value)

    def write(self, batch: WriteBatch) -> None:
        """Apply every op in `batch` in order, with one WAL append and one sync."""
        self._check_writable()
        if not len(batch):
            return
        if self._memtable.approximate_bytes >= self.options.memtable_bytes:
            self.flush()
        first = self._last_seqno + 1
        entries = [WalEntry(first + i, kind, k, v) for i, (kind, k, v) in enumerate(batch._ops)]
        try:
            self._wal.append_many(entries)
        except BaseException as exc:
            self._fail(exc)
            raise
        for entry in entries:
            self._memtable.add(entry)
            self.metrics["user_bytes"] += len(entry.key) + len(entry.value)
        self._last_seqno = entries[-1].seqno
        self.metrics["batches"] += 1

    def flush(self) -> None:
        """Write the memtable to a new L0 segment and start a fresh WAL."""
        self._check_writable()
        if not len(self._memtable):
            return
        try:
            self._flush()
            self._maybe_compact()
        except BaseException as exc:
            self._fail(exc)
            raise

    def _flush(self) -> None:
        new_log = self._alloc_file()
        new_wal = WalWriter(self._storage, wal_name(new_log), sync_every_write=self.options.sync_every_write)
        try:
            segment = self._write_segment(self._memtable.entries())
            levels = self._version.levels
            old_wal, old_log = self._wal, self._log_number
            self._publish(Version(((*levels[0], segment),) + levels[1:]), new_log)
        except BaseException:
            new_wal.close()
            raise
        self._wal = new_wal
        self._memtable = Memtable()
        old_wal.close()
        self._storage.remove(wal_name(old_log))
        self.metrics["flushes"] += 1

    def _snapshot_seqnos(self) -> list[int]:
        """Seqnos of live snapshots, ascending. Compaction keeps what they can see."""
        return sorted(self._snapshots)

    def snapshot(self) -> Snapshot:
        """A read view of the store as it is now."""
        self._check_open()
        self._snapshots[self._last_seqno] += 1
        return Snapshot(self, self._last_seqno)

    def _release_snapshot(self, seqno: int) -> None:
        self._snapshots[seqno] -= 1
        if self._snapshots[seqno] <= 0:
            del self._snapshots[seqno]

    def _maybe_compact(self) -> None:
        if not self.options.compaction:
            return
        while (c := compaction.pick(self._version.levels, self.options, self._compact_pointers)) is not None:
            self._run_compaction(c)

    def compact(self) -> None:
        """Run every compaction that is due now."""
        self._check_writable()
        try:
            self._maybe_compact()
        except BaseException as exc:
            self._fail(exc)
            raise

    def compact_all(self) -> None:
        """Merge every level into the next, down to the last one, dropping all dead data.

        Leveled compaction only rewrites a level when it overflows, so tombstones can
        sit above old values for a long time. This reclaims that space on demand.
        """
        self._check_writable()
        try:
            if len(self._memtable):
                self._flush()
            for n in range(len(self._version.levels) - 1):
                level = self._version.levels[n]
                if level:
                    lo, hi = compaction.key_range(level)
                    below = compaction.overlapping(self._version.levels[n + 1], lo, hi)
                    self._run_compaction(compaction.Compaction(n, tuple(level), below))
            # Finally rewrite the last level onto itself, dropping versions that were only
            # kept for snapshots released since it was written.
            bottom = self._version.levels[-1]
            if bottom:
                self._run_compaction(
                    compaction.Compaction(len(self._version.levels) - 2, (), tuple(bottom))
                )
        except BaseException as exc:
            self._fail(exc)
            raise

    def _run_compaction(self, c: compaction.Compaction) -> None:
        levels = self._version.levels
        outputs: list[SegmentReader] = []
        writer: SegmentWriter | None = None
        try:
            for kept in compaction.merged_output(c, levels, self._snapshot_seqnos(), merge_entries):
                if writer is None:
                    writer = self._new_writer()
                for entry in kept:
                    writer.add(entry)
                # Split only between keys: one key's versions never span two files.
                if writer.bytes_written >= self.options.target_file_bytes:
                    outputs.append(self._finish_writer(writer))
                    writer = None
            if writer is not None:
                outputs.append(self._finish_writer(writer))
                writer = None
        except BaseException:
            if writer is not None:
                writer.abandon()
            raise
        gone = {f.number for f in c.all_inputs()}
        new_levels = list(levels)
        new_levels[c.level] = tuple(f for f in levels[c.level] if f.number not in gone)
        new_levels[c.output_level] = tuple(
            sorted(
                [f for f in levels[c.output_level] if f.number not in gone] + outputs,
                key=lambda f: f.meta.smallest,
            )
        )
        self._publish(Version(tuple(new_levels)), self._log_number)  # commit point
        if c.inputs:
            self._compact_pointers[c.level] = compaction.key_range(c.inputs)[1]
        for f in c.all_inputs():
            self._storage.remove(f.name)  # open iterators keep reading (unlink semantics)
        self.metrics["compactions"] += 1
        self.metrics["compaction_bytes_read"] += sum(f.size for f in c.all_inputs())
        self.metrics["compaction_bytes_written"] += sum(f.size for f in outputs)

    # ------------------------------------------------------------------ reads

    def _get_entry(self, key: bytes, snapshot: int) -> WalEntry | None:
        entry = self._memtable.get(key, snapshot)
        if entry is not None:
            return entry
        use_bloom = self.options.bloom_bits_per_key > 0
        levels = self._version.levels
        for reader in reversed(levels[0]):  # L0 files may overlap: newest first
            entry = reader.get(key, snapshot, use_bloom=use_bloom)
            if entry is not None:
                return entry
        for level in levels[1:]:  # L1+: files are disjoint and sorted
            i = bisect_left([r.meta.largest for r in level], key)
            if i < len(level):
                entry = level[i].get(key, snapshot, use_bloom=use_bloom)
                if entry is not None:
                    return entry
        return None

    def _get(self, key: bytes, snapshot: int) -> bytes | None:
        self.metrics["gets"] += 1
        entry = self._get_entry(key, snapshot)
        return None if entry is None or entry.kind is Kind.DELETE else entry.value

    def get(self, key: bytes) -> bytes | None:
        self._check_open()
        return self._get(validate_key(key), self._last_seqno)

    def _scan(
        self, start: bytes | None, end: bytes | None, snapshot: int
    ) -> Iterator[tuple[bytes, bytes]]:
        # Capture the sources now: the scan is point-in-time (ADR 0001).
        sources = [self._memtable.entries(start)] + [
            r.entries(start) for r in self._version.files() if end is None or r.meta.smallest < end
        ]
        return self._visible(merge_entries(sources), end, snapshot)

    @staticmethod
    def _visible(
        merged: Iterator[WalEntry], end: bytes | None, snapshot: int
    ) -> Iterator[tuple[bytes, bytes]]:
        current: bytes | None = None
        for entry in merged:
            if end is not None and entry.key >= end:
                return
            if entry.key == current or entry.seqno > snapshot:
                continue  # an older version of a key already decided, or too new
            current = entry.key
            if entry.kind is Kind.PUT:
                yield entry.key, entry.value

    def scan(
        self, start: bytes | None = None, end: bytes | None = None
    ) -> Iterator[tuple[bytes, bytes]]:
        self._check_open()
        return self._checked_scan(start, end, self._last_seqno)

    def _checked_scan(
        self, start: bytes | None, end: bytes | None, snapshot: int
    ) -> Iterator[tuple[bytes, bytes]]:
        if start is not None:
            validate_key(start)
        if end is not None:
            validate_key(end)
        if start is not None and end is not None and start >= end:
            return iter(())
        return self._scan(start, end, snapshot)

    # ------------------------------------------------------------------ lifecycle

    def close(self) -> None:
        if self._state is State.CLOSED:
            return
        self._state = State.CLOSED
        self._snapshots.clear()
        try:
            self._wal.close()
        finally:
            self._storage.unlock()

    @property
    def state(self) -> State:
        return self._state

    @property
    def last_seqno(self) -> int:
        return self._last_seqno

    def space_amplification(self) -> float:
        """Bytes in live segments / bytes of live user data. Reads the whole store."""
        live = sum(len(k) + len(v) for k, v in self.scan())
        on_disk = sum(r.size for r in self._version.files())
        return on_disk / live if live else 0.0

    def check_invariants(self) -> None:
        """Raise AssertionError if the live set breaks an LSM ordering invariant."""
        levels = self._version.levels
        l0_seqnos = [(f.meta.min_seqno, f.meta.max_seqno) for f in levels[0]]
        for older, newer in zip(l0_seqnos, l0_seqnos[1:]):
            assert older[1] < newer[0], "L0 files out of seqno order"
        for n, level in enumerate(levels[1:], start=1):
            for a, b in zip(level, level[1:]):
                assert a.meta.largest < b.meta.smallest, f"L{n} files overlap or are unsorted"
        # A key's versions in a shallower level are newer than in any deeper level.
        for n in range(len(levels) - 1):
            for f in levels[n]:
                for g in (g for lv in levels[n + 1 :] for g in lv):
                    if f.meta.overlaps(g.meta.smallest, g.meta.largest):
                        newer = {e.key: e.seqno for e in f.entries()}
                        for e in g.entries():
                            if e.key in newer:
                                assert e.seqno < newer[e.key], f"{g.name} has a newer {e.key!r} than {f.name}"
        for f in self._version.files():
            prev = None
            for e in f.entries():
                assert prev is None or (prev.key, -prev.seqno) < (e.key, -e.seqno), f"{f.name} unsorted"
                prev = e
            assert prev is not None and prev.key == f.meta.largest, f"{f.name} meta wrong"

    def stats(self) -> dict:
        levels = self._version.levels
        user = self.metrics["user_bytes"]
        written = self.metrics["bytes_flushed"] + self.metrics["compaction_bytes_written"]
        counters = dict.fromkeys(_COUNTERS, 0) | dict(self.metrics)
        return {
            "files_per_level": [len(level) for level in levels],
            "live_snapshots": sum(self._snapshots.values()),
            "bytes_per_level": [sum(r.size for r in level) for level in levels],
            "write_amplification": written / user if user else 0.0,
            **counters,
        }


__all__ = ["AtlasDB", "DBFailedError", "Snapshot", "State", "Version", "WriteBatch"]
