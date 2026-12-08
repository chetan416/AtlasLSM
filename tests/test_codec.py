import pytest
from hypothesis import given, strategies as st

from atlas.api import CorruptionError
from atlas.codec import FrameStatus, Kind, WalEntry, decode_entry, encode_entry, frame, parse_frame

SEQNOS = st.integers(min_value=0, max_value=2**64 - 1)
KEYS = st.binary(min_size=1, max_size=32)
ENTRIES = st.builds(WalEntry, seqno=SEQNOS, kind=st.just(Kind.PUT), key=KEYS,
                    value=st.binary(max_size=64)) | \
          st.builds(WalEntry, seqno=SEQNOS, kind=st.just(Kind.DELETE), key=KEYS,
                    value=st.just(b""))


@given(ENTRIES)
def test_entry_roundtrip(entry):
    assert decode_entry(encode_entry(entry)) == entry


@given(ENTRIES)
def test_every_truncated_payload_is_rejected(entry):
    payload = encode_entry(entry)
    for cut in range(len(payload)):
        with pytest.raises(CorruptionError):
            decode_entry(payload[:cut])


def test_delete_with_value_is_a_programming_error():
    with pytest.raises(ValueError):
        encode_entry(WalEntry(1, Kind.DELETE, b"k", b"v"))


def test_unknown_kind_is_corruption():
    payload = bytearray(encode_entry(WalEntry(1, Kind.PUT, b"k", b"v")))
    payload[8] = 99  # kind byte sits right after the 8-byte seqno
    with pytest.raises(CorruptionError):
        decode_entry(bytes(payload))


def test_frames_parse_in_sequence():
    buf = frame(b"hello") + frame(b"")
    status, payload, offset = parse_frame(buf, 0)
    assert (status, payload) == (FrameStatus.OK, b"hello")
    status, payload, offset = parse_frame(buf, offset)
    assert (status, payload) == (FrameStatus.OK, b"")
    assert parse_frame(buf, offset)[0] is FrameStatus.END