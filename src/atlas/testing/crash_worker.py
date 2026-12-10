"""Child process for crash tests: appends WAL entries forever, acking each on stdout.

Usage: python -m atlas.testing.crash_worker <wal_path> <start_seqno> <mode>
  mode = "sync"     -> WalWriter, durable sync on every append
         "nosync"   -> WalWriter, no sync (still survives process kill)
         "buffered" -> DELIBERATELY BROKEN: Python buffered file; loses acked writes
"""
from __future__ import annotations

import os
import sys
from collections.abc import Callable

from atlas.codec import Kind, WalEntry, encode_entry, frame
from atlas.storage import OsStorage
from atlas.wal import WalWriter


def expected_entry(seqno: int) -> WalEntry:
    """Deterministic workload: the parent can recompute exactly what entry N must be."""
    if seqno % 7 == 0:
        return WalEntry(seqno, Kind.DELETE, b"k%08d" % (seqno - 1))
    value = bytes([seqno % 251]) * (seqno % 300)  # varying sizes => tears land everywhere
    return WalEntry(seqno, Kind.PUT, b"k%08d" % seqno, value)


def _make_writer(path: str, mode: str) -> Callable[[WalEntry], None]:
    if mode == "buffered":
        # Deliberately bypasses Storage: this is the bug the harness must catch.
        f = open(path, "ab")  # noqa: SIM115 - intentionally never flushed

        def buffered_append(entry: WalEntry) -> None:
            f.write(frame(encode_entry(entry)))

        return buffered_append
    if mode not in ("sync", "nosync"):
        raise SystemExit(f"unknown mode: {mode}")
    directory, name = os.path.split(os.path.abspath(path))
    writer = WalWriter(OsStorage(directory), name, sync_every_write=(mode == "sync"))
    return writer.append


def main() -> None:
    path, start, mode = sys.argv[1], int(sys.argv[2]), sys.argv[3]
    append = _make_writer(path, mode)
    out = sys.stdout
    out.write("READY\n")
    out.flush()
    seqno = start
    while True:  # runs until the parent kills us
        append(expected_entry(seqno))
        out.write(f"{seqno}\n")  # ack is sent only after append() returned
        out.flush()
        seqno += 1


if __name__ == "__main__":
    main()
