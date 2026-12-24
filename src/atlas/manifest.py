"""The manifest: the single source of truth for which files are live.

It is rewritten whole on every change and published atomically:

    write MANIFEST.tmp -> sync it -> sync the directory -> rename over MANIFEST
    -> sync the directory

After a crash, MANIFEST is either the old version or the new one (ADR 0005, A3/A4).
The publish is the commit point of every flush and compaction: a segment not listed
in MANIFEST is an orphan, and a WAL numbered below `log_number` is obsolete.

Encoding: one codec frame (crc32 | length | payload) whose payload is JSON.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

from atlas.api import CorruptionError
from atlas.codec import FrameStatus, frame, parse_frame
from atlas.segment import SegmentMeta
from atlas.storage import Storage

MANIFEST = "MANIFEST"
MANIFEST_TMP = "MANIFEST.tmp"
MANIFEST_FORMAT = 1


@dataclass(frozen=True)
class ManifestState:
    next_file: int = 1        # file numbers are never reused
    last_seqno: int = 0       # highest seqno contained in the listed segments
    log_number: int = 0       # WALs numbered >= this still need replay
    levels: tuple[tuple[SegmentMeta, ...], ...] = field(default_factory=tuple)

    def encode(self) -> bytes:
        doc = {
            "format": MANIFEST_FORMAT,
            "next_file": self.next_file,
            "last_seqno": self.last_seqno,
            "log_number": self.log_number,
            "levels": [[m.to_json() for m in level] for level in self.levels],
        }
        return frame(json.dumps(doc, separators=(",", ":")).encode())

    @classmethod
    def decode(cls, data: bytes) -> ManifestState:
        status, payload, end = parse_frame(data, 0)
        if status is not FrameStatus.OK or end != len(data):
            raise CorruptionError("MANIFEST is damaged")
        doc = json.loads(payload)
        if doc.get("format") != MANIFEST_FORMAT:
            raise CorruptionError(f"MANIFEST format {doc.get('format')}, expected {MANIFEST_FORMAT}")
        levels = tuple(tuple(SegmentMeta.from_json(m) for m in level) for level in doc["levels"])
        return cls(doc["next_file"], doc["last_seqno"], doc["log_number"], levels)


def load(storage: Storage) -> ManifestState | None:
    if not storage.exists(MANIFEST):
        return None
    return ManifestState.decode(storage.read(MANIFEST))


def publish(storage: Storage, state: ManifestState) -> None:
    if storage.exists(MANIFEST_TMP):
        storage.remove(MANIFEST_TMP)
    f = storage.open_append(MANIFEST_TMP)
    try:
        f.append(state.encode())
        f.sync()
    finally:
        f.close()
    # Make every file the new state refers to (new segments, the tmp file) durable
    # before the rename can be: otherwise a crash could keep the new MANIFEST but lose
    # a segment it lists (directory changes may persist in any order, ADR 0005 A2).
    storage.sync_dir()
    storage.rename(MANIFEST_TMP, MANIFEST)
    storage.sync_dir()
