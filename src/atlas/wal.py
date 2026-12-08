from __future__ import annotations

import os
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Self

from atlas.api import CorruptionError
from atlas.codec import FrameStatus, WalEntry, decode_entry, encode_entry, frame, parse_frame
from atlas.fileio import durable_sync

_write = os.write  # fault-injection seam: tests replace this to simulate disk errors


class WalWriterError(RuntimeError):
    """The writer is closed, or unusable after an earlier write/sync failure."""


class WalWriter:
    """Appends framed entries to one WAL file. Owns exactly one file descriptor."""

    def __init__(self, path: str | os.PathLike[str], *, sync_every_write: bool = True) -> None:
        self._fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        self._sync_every_write = sync_every_write
        self._failed = False
        self._closed = False

    def append(self, entry: WalEntry) -> None:
        self._check_usable()
        data = memoryview(frame(encode_entry(entry)))  # encode errors happen before any I/O
        try:
            while data:
                written = _write(self._fd, data)
                if written == 0:
                    raise OSError("os.write wrote 0 bytes")
                data = data[written:]
            if self._sync_every_write:
                durable_sync(self._fd)
        except BaseException:
            self._failed = True
            raise

    def sync(self) -> None:
        self._check_usable()
        try:
            durable_sync(self._fd)
        except BaseException:
            self._failed = True
            raise

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        os.close(self._fd)

    def _check_usable(self) -> None:
        if self._closed:
            raise WalWriterError("WAL writer is closed")
        if self._failed:
            raise WalWriterError("WAL writer failed earlier; reopen and recover")

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


class TailStatus(Enum):
    CLEAN = "clean"      # file ends exactly at a record boundary
    TORN = "torn"        # file ends mid-record (normal after a crash)
    CORRUPT = "corrupt"  # a complete record failed validation


@dataclass(frozen=True, slots=True)
class WalReadResult:
    entries: list[WalEntry]
    valid_bytes: int   # offset just past the last good record
    total_bytes: int
    status: TailStatus


def read_wal(path: str | os.PathLike[str]) -> WalReadResult:
    buf = Path(path).read_bytes()
    entries: list[WalEntry] = []
    offset = 0
    while True:
        status, payload, next_offset = parse_frame(buf, offset)
        if status is FrameStatus.END:
            tail = TailStatus.CLEAN
            break
        if status is FrameStatus.TORN:
            tail = TailStatus.TORN
            break
        if status is FrameStatus.CORRUPT:
            tail = TailStatus.CORRUPT
            break
        try:
            entries.append(decode_entry(payload))
        except CorruptionError:
            tail = TailStatus.CORRUPT
            break
        offset = next_offset
    return WalReadResult(entries, offset, len(buf), tail)


def truncate_wal(path: str | os.PathLike[str], size: int) -> None:
    """Cut the file back to `size` bytes and make the truncation durable."""
    fd = os.open(path, os.O_WRONLY)
    try:
        os.ftruncate(fd, size)
        durable_sync(fd)
    finally:
        os.close(fd)