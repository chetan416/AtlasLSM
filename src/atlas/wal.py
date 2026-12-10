from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Self

from atlas.api import CorruptionError
from atlas.codec import FrameStatus, WalEntry, decode_entry, encode_entry, frame, parse_frame
from atlas.storage import AppendFile, Storage


class WalWriterError(RuntimeError):
    """The writer is closed, or unusable after an earlier write/sync failure."""


class WalWriter:
    """Appends framed entries to one WAL file through a Storage."""

    def __init__(self, storage: Storage, name: str, *, sync_every_write: bool = True) -> None:
        created = not storage.exists(name)
        self._file: AppendFile = storage.open_append(name)
        if created:
            # A new file's directory entry is not durable until the directory is
            # synced (ADR 0005, A4); without this, power loss could drop the whole log.
            try:
                storage.sync_dir()
            except BaseException:
                self._file.close()
                raise
        self._sync_every_write = sync_every_write
        self._failed = False
        self._closed = False

    def append(self, entry: WalEntry) -> None:
        self._check_usable()
        data = frame(encode_entry(entry))  # encode errors happen before any I/O
        try:
            self._file.append(data)
            if self._sync_every_write:
                self._file.sync()
        except BaseException:
            self._failed = True
            raise

    def sync(self) -> None:
        self._check_usable()
        try:
            self._file.sync()
        except BaseException:
            self._failed = True
            raise

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._file.close()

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


def read_wal(storage: Storage, name: str) -> WalReadResult:
    buf = storage.read(name)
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


def truncate_wal(storage: Storage, name: str, size: int) -> None:
    """Cut the file back to `size` bytes and make the truncation durable."""
    storage.truncate(name, size)
