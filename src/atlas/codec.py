from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass
from enum import Enum, IntEnum

from atlas.api import CorruptionError


class Kind(IntEnum):
    PUT = 1
    DELETE = 2


@dataclass(frozen=True, slots=True)
class WalEntry:
    seqno: int
    kind: Kind
    key: bytes
    value: bytes = b""


# ---- entry payload: seqno u64 | kind u8 | key_len u32 | key | val_len u32 | value

_ENTRY_PREFIX = struct.Struct("<QBI")
_U32 = struct.Struct("<I")


def encode_entry(entry: WalEntry) -> bytes:
    if entry.kind is Kind.DELETE and entry.value:
        raise ValueError("delete entries carry no value")
    return b"".join(
        (
            _ENTRY_PREFIX.pack(entry.seqno, entry.kind, len(entry.key)),
            entry.key,
            _U32.pack(len(entry.value)),
            entry.value,
        )
    )


def decode_entry(payload: bytes) -> WalEntry:
    try:
        seqno, kind_raw, key_len = _ENTRY_PREFIX.unpack_from(payload, 0)
        pos = _ENTRY_PREFIX.size
        key = payload[pos : pos + key_len]
        pos += key_len
        (val_len,) = _U32.unpack_from(payload, pos)
        pos += _U32.size
        value = payload[pos : pos + val_len]
        pos += val_len
        kind = Kind(kind_raw)
    except (struct.error, ValueError) as exc:
        raise CorruptionError(f"malformed entry: {exc}") from exc
    if len(key) != key_len or len(value) != val_len or pos != len(payload):
        raise CorruptionError("entry lengths do not match payload size")
    return WalEntry(seqno, kind, key, value)


# ---- frame: crc32 u32 | length u32 | payload   (crc covers length + payload)

HEADER = struct.Struct("<II")
HEADER_SIZE = HEADER.size
MAX_PAYLOAD = 32 * 1024 * 1024


class FrameStatus(Enum):
    OK = "ok"
    END = "end"          # clean end of buffer
    TORN = "torn"        # buffer ends mid-record
    CORRUPT = "corrupt"  # complete record failed validation


def _checksum(length_bytes: bytes, payload: bytes) -> int:
    return zlib.crc32(payload, zlib.crc32(length_bytes))


def frame(payload: bytes) -> bytes:
    if len(payload) > MAX_PAYLOAD:
        raise ValueError(f"payload too large: {len(payload)}")
    length_bytes = _U32.pack(len(payload))
    return _U32.pack(_checksum(length_bytes, payload)) + length_bytes + payload


def parse_frame(buf: bytes, offset: int) -> tuple[FrameStatus, bytes, int]:
    """Return (status, payload, next_offset). payload is empty unless status is OK."""
    remaining = len(buf) - offset
    if remaining == 0:
        return FrameStatus.END, b"", offset
    if remaining < HEADER_SIZE:
        return FrameStatus.TORN, b"", offset
    crc, length = HEADER.unpack_from(buf, offset)
    if length > MAX_PAYLOAD:
        return FrameStatus.CORRUPT, b"", offset
    end = offset + HEADER_SIZE + length
    if end > len(buf):
        return FrameStatus.TORN, b"", offset
    payload = buf[offset + HEADER_SIZE : end]
    if _checksum(buf[offset + 4 : offset + 8], payload) != crc:
        return FrameStatus.CORRUPT, b"", offset
    return FrameStatus.OK, payload, end