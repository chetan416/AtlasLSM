"""Immutable sorted segment files (SSTables).

Layout (all integers little-endian; every block is a codec frame: crc32 | len | payload):

    data block 0 | ... | data block N-1 | bloom block | index block | meta block | footer

- data block payload: repeated (u32 entry_len | encoded WalEntry), in (key asc, seqno
  desc) order. All versions of one key are in the same block.
- bloom block payload: bloom.build() over the distinct keys (empty when disabled).
- index block payload: per data block, (u32 key_len | last key | u64 offset | u32 length).
  This is the sparse index: one entry per block, not per key.
- meta block payload: JSON with entry count, seqno range and key range.
- footer (fixed size): magic "ATLASSEG" | u32 version | (u64 offset, u32 length) for
  bloom, index and meta | u32 crc32 of everything before it in the footer.
"""
from __future__ import annotations

import json
import struct
import weakref
import zlib
from bisect import bisect_left
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass

from atlas import bloom
from atlas.api import CorruptionError
from atlas.codec import FrameStatus, WalEntry, decode_entry, encode_entry, frame, parse_frame
from atlas.storage import ReadFile, Storage

SEG_MAGIC = b"ATLASSEG"
SEG_VERSION = 1
_FOOTER_BODY = struct.Struct("<8sIQIQIQI")
_FOOTER = struct.Struct("<8sIQIQIQII")
FOOTER_SIZE = _FOOTER.size
_U32 = struct.Struct("<I")
_INDEX_TAIL = struct.Struct("<QI")


@dataclass(frozen=True, slots=True)
class SegmentMeta:
    number: int
    size: int
    entries: int
    smallest: bytes
    largest: bytes
    min_seqno: int
    max_seqno: int

    def to_json(self) -> dict:
        return {
            "number": self.number,
            "size": self.size,
            "entries": self.entries,
            "smallest": self.smallest.hex(),
            "largest": self.largest.hex(),
            "min_seqno": self.min_seqno,
            "max_seqno": self.max_seqno,
        }

    @classmethod
    def from_json(cls, d: dict) -> SegmentMeta:
        return cls(
            d["number"], d["size"], d["entries"], bytes.fromhex(d["smallest"]),
            bytes.fromhex(d["largest"]), d["min_seqno"], d["max_seqno"],
        )

    def overlaps(self, smallest: bytes, largest: bytes) -> bool:
        return not (self.largest < smallest or self.smallest > largest)


def segment_name(number: int) -> str:
    return f"{number:06d}.seg"


class SegmentWriter:
    """Writes one segment. Entries must arrive in (key asc, seqno desc) order."""

    def __init__(self, storage: Storage, number: int, *, block_bytes: int, bloom_bits_per_key: int) -> None:
        self._number = number
        self._file = storage.open_append(segment_name(number))
        self._block_bytes = block_bytes
        self._bloom_bits = bloom_bits_per_key
        self._offset = 0
        self._block = bytearray()
        self._block_last_key: bytes | None = None
        self._index = bytearray()
        self._keys: list[bytes] = []
        self._count = 0
        self._smallest: bytes | None = None
        self._last: WalEntry | None = None
        self._min_seqno: int | None = None
        self._max_seqno = 0

    @property
    def bytes_written(self) -> int:
        return self._offset + len(self._block)

    @property
    def last_key(self) -> bytes | None:
        return None if self._last is None else self._last.key

    def add(self, entry: WalEntry) -> None:
        last = self._last
        if last is not None and (entry.key, -entry.seqno) <= (last.key, -last.seqno):
            raise ValueError("segment entries out of order")
        new_key = last is None or entry.key != last.key
        if new_key and len(self._block) >= self._block_bytes:
            self._finish_block()  # only between keys: a key's versions share a block
        encoded = encode_entry(entry)
        self._block += _U32.pack(len(encoded)) + encoded
        self._block_last_key = entry.key
        if new_key:
            self._keys.append(entry.key)
        if self._smallest is None:
            self._smallest = entry.key
        self._last = entry
        self._count += 1
        self._min_seqno = entry.seqno if self._min_seqno is None else min(self._min_seqno, entry.seqno)
        self._max_seqno = max(self._max_seqno, entry.seqno)

    def _finish_block(self) -> None:
        if not self._block:
            return
        data = frame(bytes(self._block))
        self._file.append(data)
        key = self._block_last_key
        assert key is not None
        self._index += _U32.pack(len(key)) + key + _INDEX_TAIL.pack(self._offset, len(data))
        self._offset += len(data)
        self._block = bytearray()

    def _write_block(self, payload: bytes) -> tuple[int, int]:
        data = frame(payload)
        self._file.append(data)
        start = self._offset
        self._offset += len(data)
        return start, len(data)

    def finish(self) -> SegmentMeta:
        """Write bloom, index, meta and footer; sync; close. The caller syncs the directory."""
        if self._count == 0:
            raise ValueError("refusing to write an empty segment")
        self._finish_block()
        bloom_data = bloom.build(self._keys, self._bloom_bits) if self._bloom_bits else b""
        bloom_loc = self._write_block(bloom_data)
        index_loc = self._write_block(bytes(self._index))
        assert self._smallest is not None and self._last is not None and self._min_seqno is not None
        meta = SegmentMeta(
            self._number, 0, self._count, self._smallest, self._last.key,
            self._min_seqno, self._max_seqno,
        )
        meta_loc = self._write_block(json.dumps(meta.to_json()).encode())
        body = _FOOTER_BODY.pack(SEG_MAGIC, SEG_VERSION, *bloom_loc, *index_loc, *meta_loc)
        footer = body + _U32.pack(zlib.crc32(body))
        self._file.append(footer)
        self._offset += len(footer)
        self._file.sync()
        self._file.close()
        return SegmentMeta(
            meta.number, self._offset, meta.entries, meta.smallest, meta.largest,
            meta.min_seqno, meta.max_seqno,
        )

    def abandon(self) -> None:
        self._file.close()


class SegmentReader:
    def __init__(self, storage: Storage, number: int, metrics: Counter[str] | None = None) -> None:
        self.number = number
        self.name = segment_name(number)
        self._metrics = metrics if metrics is not None else Counter()
        self._file: ReadFile = storage.open_read(self.name)
        weakref.finalize(self, self._file.close)
        size = self._file.size()
        if size < FOOTER_SIZE:
            raise CorruptionError(f"{self.name}: too small to be a segment")
        magic, version, b_off, b_len, i_off, i_len, m_off, m_len, crc = _FOOTER.unpack(
            self._file.read_at(size - FOOTER_SIZE, FOOTER_SIZE)
        )
        body = _FOOTER_BODY.pack(magic, version, b_off, b_len, i_off, i_len, m_off, m_len)
        if magic != SEG_MAGIC or zlib.crc32(body) != crc:
            raise CorruptionError(f"{self.name}: bad footer")
        if version != SEG_VERSION:
            raise CorruptionError(f"{self.name}: segment format version {version}, expected {SEG_VERSION}")
        self.size = size
        self._bloom = self._read_block(b_off, b_len)
        index = self._read_block(i_off, i_len)
        meta = json.loads(self._read_block(m_off, m_len))
        meta["number"], meta["size"] = number, size
        self.meta = SegmentMeta.from_json(meta)
        self._last_keys: list[bytes] = []
        self._locations: list[tuple[int, int]] = []
        pos = 0
        while pos < len(index):
            (klen,) = _U32.unpack_from(index, pos)
            pos += 4
            self._last_keys.append(index[pos : pos + klen])
            pos += klen
            self._locations.append(_INDEX_TAIL.unpack_from(index, pos))
            pos += _INDEX_TAIL.size

    def _read_block(self, offset: int, length: int) -> bytes:
        buf = self._file.read_at(offset, length)
        self._metrics["bytes_read"] += len(buf)
        status, payload, end = parse_frame(buf, 0)
        if status is not FrameStatus.OK or end != length:
            raise CorruptionError(f"{self.name}: damaged block at offset {offset}")
        return payload

    def _block_entries(self, i: int) -> list[WalEntry]:
        self._metrics["blocks_read"] += 1
        data = self._read_block(*self._locations[i])
        entries, pos = [], 0
        while pos < len(data):
            (n,) = _U32.unpack_from(data, pos)
            pos += 4
            entries.append(decode_entry(data[pos : pos + n]))
            pos += n
        return entries

    def get(self, key: bytes, snapshot: int, *, use_bloom: bool = True) -> WalEntry | None:
        """Newest version of `key` with seqno <= snapshot in this segment, or None."""
        if key < self.meta.smallest or key > self.meta.largest:
            return None
        self._metrics["files_consulted"] += 1
        if use_bloom and self._bloom:
            self._metrics["bloom_checks"] += 1
            if not bloom.may_contain(self._bloom, key):
                self._metrics["bloom_negatives"] += 1
                return None
        i = bisect_left(self._last_keys, key)
        found_key = False
        if i < len(self._last_keys):
            for entry in self._block_entries(i):
                if entry.key == key:
                    found_key = True
                    if entry.seqno <= snapshot:
                        return entry
                elif entry.key > key:
                    break
        if not found_key and use_bloom and self._bloom:
            self._metrics["bloom_false_positives"] += 1
        return None

    def entries(self, start: bytes | None = None) -> Iterator[WalEntry]:
        """All versions from `start` on, in (key asc, seqno desc) order, read lazily."""
        i = 0 if start is None else bisect_left(self._last_keys, start)
        for block in range(i, len(self._last_keys)):
            for entry in self._block_entries(block):
                if start is None or entry.key >= start:
                    yield entry
