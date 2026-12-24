from __future__ import annotations

import random

import pytest

from atlas.codec import Kind, WalEntry
from atlas.storage import SimStorage
from atlas.wal import (
    WAL_HEADER,
    TailStatus,
    UnsupportedFormatError,
    WalWriter,
    WalWriterError,
    read_wal,
    truncate_wal,
)

H = len(WAL_HEADER)

ENTRIES = [
    WalEntry(1, Kind.PUT, b"a", b"1"),
    WalEntry(2, Kind.PUT, b"b", b""),            # empty value
    WalEntry(3, Kind.DELETE, b"a"),
    WalEntry(4, Kind.PUT, b"key-4", b"v" * 40),
]


def write_log(entries, *, sync_every_write=True) -> tuple[SimStorage, bytes]:
    s = SimStorage()
    with WalWriter(s, "w.log", sync_every_write=sync_every_write) as w:
        for e in entries:
            w.append(e)
    return s, s.read("w.log")


def storage_with(data: bytes) -> SimStorage:
    s = SimStorage()
    f = s.open_append("w.log")
    f.append(data)
    f.close()
    return s


def record_ends(entries) -> list[int]:
    """Byte offset just past each record."""
    ends, total = [], 0
    for i in range(len(entries)):
        total = len(write_log(entries[: i + 1])[1])
        ends.append(total)
    return ends


def test_roundtrip():
    s, _ = write_log(ENTRIES)
    result = read_wal(s, "w.log")
    assert result.entries == ENTRIES
    assert result.status is TailStatus.CLEAN
    assert result.valid_bytes == result.total_bytes


def test_empty_log_is_clean():
    s, _ = write_log([])
    result = read_wal(s, "w.log")
    assert (result.entries, result.status, result.valid_bytes) == ([], TailStatus.CLEAN, H)


def test_zero_byte_file_is_an_empty_clean_log():
    result = read_wal(storage_with(b""), "w.log")
    assert (result.entries, result.status, result.valid_bytes) == ([], TailStatus.CLEAN, 0)


def test_wrong_magic_is_corrupt():
    _, data = write_log(ENTRIES)
    result = read_wal(storage_with(b"XXXX" + data[4:]), "w.log")
    assert result.status is TailStatus.CORRUPT and result.entries == []


def test_unknown_format_version_is_rejected():
    _, data = write_log(ENTRIES)
    with pytest.raises(UnsupportedFormatError):
        read_wal(storage_with(data[:4] + (2).to_bytes(2, "little") + data[6:]), "w.log")


def test_truncation_at_every_byte():
    _, data = write_log(ENTRIES)
    ends = record_ends(ENTRIES)
    for cut in range(len(data) + 1):
        result = read_wal(storage_with(data[:cut]), "w.log")
        complete = sum(1 for end in ends if end <= cut)
        assert result.entries == ENTRIES[:complete], f"cut={cut}"
        if cut < H:  # torn header: nothing valid yet
            expected_valid = 0
        else:
            expected_valid = ends[complete - 1] if complete else H
        assert result.valid_bytes == expected_valid, f"cut={cut}"
        expected = TailStatus.CLEAN if cut == result.valid_bytes else TailStatus.TORN
        assert result.status is expected, f"cut={cut}"


def test_every_single_bit_flip_yields_only_a_clean_prefix():
    _, data = write_log(ENTRIES)
    ends = record_ends(ENTRIES)
    for pos in range(len(data)):
        damaged_record = 0 if pos < H else next(i for i, end in enumerate(ends) if pos < end)
        for bit in range(8):
            buf = bytearray(data)
            buf[pos] ^= 1 << bit
            where = f"pos={pos} bit={bit}"
            if 4 <= pos < 6:  # the version field
                with pytest.raises(UnsupportedFormatError):
                    read_wal(storage_with(bytes(buf)), "w.log")
                continue
            result = read_wal(storage_with(bytes(buf)), "w.log")
            # Never a modified entry, never anything after the damage.
            assert result.entries == ENTRIES[:damaged_record], where
            # A flipped length can look like a torn tail (ADR 0002 known limitation);
            # anything else must be reported as corruption, never as clean.
            assert result.status is not TailStatus.CLEAN, where


def test_truncate_then_append_repairs_a_torn_tail():
    _, data = write_log(ENTRIES)
    s = storage_with(data[:-3])
    torn = read_wal(s, "w.log")
    assert torn.status is TailStatus.TORN
    truncate_wal(s, "w.log", torn.valid_bytes)
    with WalWriter(s, "w.log") as w:
        w.append(WalEntry(99, Kind.PUT, b"z", b"z"))
    result = read_wal(s, "w.log")
    assert result.status is TailStatus.CLEAN
    assert result.entries == ENTRIES[:-1] + [WalEntry(99, Kind.PUT, b"z", b"z")]


# ---- sync policy is observable


@pytest.mark.parametrize("sync_every_write, expected_syncs", [(True, 5), (False, 0)])  # +1: the header
def test_sync_called_exactly_when_policy_says(sync_every_write, expected_syncs):
    s, _ = write_log(ENTRIES, sync_every_write=sync_every_write)
    assert s.calls["sync"] == expected_syncs


def test_creating_a_log_syncs_the_directory_once():
    s = SimStorage()
    WalWriter(s, "w.log").close()
    WalWriter(s, "w.log").close()  # reopening an existing file needs no dir sync
    assert s.calls["sync_dir"] == 1


# ---- fault injection: the writer poisons itself


@pytest.mark.parametrize("op", ["append", "sync"])
def test_failed_write_or_sync_poisons_the_writer(op):
    s = SimStorage()
    w = WalWriter(s, "w.log")
    w.append(ENTRIES[0])
    s.fail(op)
    with pytest.raises(OSError):
        w.append(ENTRIES[1])
    with pytest.raises(WalWriterError):
        w.append(ENTRIES[2])
    with pytest.raises(WalWriterError):
        w.sync()


def test_short_write_leaves_a_torn_tail_and_keeps_earlier_entries():
    s = SimStorage()
    w = WalWriter(s, "w.log")
    w.append(ENTRIES[0])
    s.fail("append", keep=5)
    with pytest.raises(OSError):
        w.append(ENTRIES[1])
    result = read_wal(s, "w.log")
    assert result.entries == ENTRIES[:1]
    assert result.status is TailStatus.TORN


def test_failed_dir_sync_on_create_raises():
    s = SimStorage()
    s.fail("sync_dir")
    with pytest.raises(OSError):
        WalWriter(s, "w.log")


def test_closed_writer_rejects_appends():
    s = SimStorage()
    w = WalWriter(s, "w.log")
    w.close()
    w.close()
    with pytest.raises(WalWriterError):
        w.append(ENTRIES[0])


# ---- simulated power loss (ADR 0005, F2)


def workload(n: int) -> list[WalEntry]:
    return [WalEntry(i, Kind.PUT, b"k%d" % i, bytes([i % 256]) * (i % 50)) for i in range(1, n + 1)]


@pytest.mark.parametrize("seed", range(200))
def test_power_loss_never_loses_a_synced_append(seed):
    rng = random.Random(seed)
    entries = workload(rng.randint(0, 30))
    s = SimStorage()
    w = WalWriter(s, "w.log", sync_every_write=True)
    for e in entries:
        w.append(e)  # each returned append is acknowledged
    after = s.crash(rng)
    result = read_wal(after, "w.log")
    assert result.entries == entries
    assert result.status is TailStatus.CLEAN


@pytest.mark.parametrize("seed", range(200))
def test_power_loss_without_sync_leaves_a_valid_prefix(seed):
    rng = random.Random(seed)
    entries = workload(rng.randint(1, 30))
    s = SimStorage()
    w = WalWriter(s, "w.log", sync_every_write=False)
    for e in entries:
        w.append(e)
    after = s.crash(rng)
    result = read_wal(after, "w.log")  # dir entry was synced at create, so the file exists
    assert result.entries == entries[: len(result.entries)]
    assert result.status is not TailStatus.CORRUPT


def test_power_loss_mid_append_is_a_torn_tail_after_the_synced_entries():
    seen_torn = False
    for seed in range(100):
        rng = random.Random(seed)
        s = SimStorage()
        w = WalWriter(s, "w.log")
        for e in ENTRIES[:2]:
            w.append(e)
        s.fail("sync")  # the third append reaches the file but is never synced
        with pytest.raises(OSError):
            w.append(ENTRIES[2])
        result = read_wal(s.crash(rng), "w.log")
        assert result.entries[:2] == ENTRIES[:2]
        assert len(result.entries) <= 3
        seen_torn |= result.status is TailStatus.TORN
    assert seen_torn
