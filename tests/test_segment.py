from __future__ import annotations

import random
from collections import Counter

import pytest
from hypothesis import given, settings, strategies as st

from atlas import bloom
from atlas.api import CorruptionError
from atlas.codec import Kind, WalEntry
from atlas.engine import AtlasDB
from atlas.options import Options
from atlas.segment import SegmentReader, SegmentWriter, segment_name
from atlas.storage import SimStorage


def write_segment(entries, *, block_bytes=64, bloom_bits=10) -> tuple[SimStorage, Counter]:
    s = SimStorage()
    w = SegmentWriter(s, 1, block_bytes=block_bytes, bloom_bits_per_key=bloom_bits)
    for e in entries:
        w.add(e)
    w.finish()
    return s, Counter()


def versions(n_keys=50, per_key=3) -> list[WalEntry]:
    out, seq = [], 0
    for v in range(per_key):
        for k in range(n_keys):
            seq += 1
            kind = Kind.DELETE if (k + v) % 5 == 0 else Kind.PUT
            out.append(WalEntry(seq, kind, b"key%03d" % k, b"" if kind is Kind.DELETE else b"v%d" % seq))
    return sorted(out, key=lambda e: (e.key, -e.seqno))


# ---- Bloom filter


@settings(max_examples=50)
@given(st.sets(st.binary(min_size=1, max_size=16), max_size=300), st.integers(1, 20))
def test_bloom_never_gives_a_false_negative(keys, bits_per_key):
    data = bloom.build(keys, bits_per_key)
    assert all(bloom.may_contain(data, k) for k in keys)


@pytest.mark.parametrize("bits_per_key", [5, 10, 16])
def test_bloom_false_positive_rate_is_near_the_design_target(bits_per_key):
    keys = [b"in-%d" % i for i in range(10_000)]
    data = bloom.build(keys, bits_per_key)
    probes = 50_000
    fp = sum(bloom.may_contain(data, b"out-%d" % i) for i in range(probes)) / probes
    target = bloom.expected_fp_rate(bits_per_key)
    assert fp <= target * 1.5 + 0.001, (fp, target)


# ---- segment format


def test_roundtrip_all_versions_in_order():
    entries = versions()
    s, _ = write_segment(entries)
    r = SegmentReader(s, 1)
    assert list(r.entries()) == entries
    assert r.meta.entries == len(entries)
    assert (r.meta.smallest, r.meta.largest) == (b"key000", b"key049")
    assert r.meta.min_seqno == 1 and r.meta.max_seqno == 150


def test_entries_from_a_start_key():
    entries = versions()
    s, _ = write_segment(entries)
    got = list(SegmentReader(s, 1).entries(b"key025"))
    assert got == [e for e in entries if e.key >= b"key025"]


def test_get_honours_snapshot_and_reads_one_block():
    entries = versions()
    s, _ = write_segment(entries)
    metrics: Counter[str] = Counter()
    r = SegmentReader(s, 1, metrics)
    for snapshot in (60, 120, 150):
        for k in range(50):
            key = b"key%03d" % k
            expected = next((e for e in entries if e.key == key and e.seqno <= snapshot), None)
            before = metrics["blocks_read"]
            assert r.get(key, snapshot) == expected
            assert metrics["blocks_read"] - before <= 1  # the sparse index finds the block


def test_versions_of_one_key_never_split_across_blocks():
    entries = [WalEntry(seq, Kind.PUT, b"hot", b"x" * 40) for seq in range(30, 0, -1)]
    s, _ = write_segment(entries, block_bytes=32)
    r = SegmentReader(s, 1)
    assert r.get(b"hot", 5) == entries[-5]
    assert len(r._last_keys) == 1


def test_out_of_order_entries_are_rejected():
    s = SimStorage()
    w = SegmentWriter(s, 1, block_bytes=64, bloom_bits_per_key=10)
    w.add(WalEntry(2, Kind.PUT, b"b", b""))
    with pytest.raises(ValueError):
        w.add(WalEntry(3, Kind.PUT, b"a", b""))


def test_every_damaged_byte_is_detected_or_harmless():
    entries = versions(10, 2)
    s, _ = write_segment(entries, bloom_bits=0)
    data = s.read(segment_name(1))
    for pos in range(len(data)):
        damaged = SimStorage()
        f = damaged.open_append(segment_name(1))
        f.append(data[:pos] + bytes([data[pos] ^ 0x40]) + data[pos + 1 :])
        f.close()
        try:
            got = list(SegmentReader(damaged, 1).entries())
        except CorruptionError:
            continue
        assert got == entries, f"pos={pos}: damaged segment returned wrong data"


# ---- optimizations never change answers


def test_results_identical_with_and_without_bloom():
    runs = []
    for bits in (0, 10):
        db = AtlasDB(SimStorage(), Options(memtable_bytes=500, bloom_bits_per_key=bits, compaction=False))
        rng = random.Random(1)
        for _ in range(2000):
            db.put(b"k%04d" % rng.randrange(500), b"v%d" % rng.randrange(10**6))
        runs.append(([db.get(b"k%04d" % i) for i in range(1000)], list(db.scan())))
        db.close()
    assert runs[0] == runs[1]


def test_bloom_reduces_files_consulted_for_absent_keys():
    consulted = {}
    for bits in (0, 10):
        db = AtlasDB(SimStorage(), Options(memtable_bytes=500, bloom_bits_per_key=bits, compaction=False))
        for i in range(2000):
            db.put(b"k%05d" % (i * 2), b"v" * 20)  # even keys only
        db.metrics.clear()
        for i in range(2000):
            assert db.get(b"k%05d" % (i * 2 + 1)) is None  # odd keys are absent
        consulted[bits] = db.metrics["blocks_read"]
        db.close()
    assert consulted[10] < consulted[0] / 5, consulted
