"""AtlasDB: recovery, failure handling and simulated crashes at every storage call."""
from __future__ import annotations

import random

import pytest

from atlas.api import CorruptionError, StoreClosedError
from atlas.engine import AtlasDB, DBFailedError, State
from atlas.options import Options
from atlas.segment import segment_name
from atlas.storage import OsStorage, SimStorage, StorageLockedError
from atlas.testing.workload import apply, model_after, op_at, run

TINY = Options(memtable_bytes=600, block_bytes=128)


def contents(db: AtlasDB) -> dict[bytes, bytes]:
    return dict(db.scan())


def check_matches(db: AtlasDB, model: dict[bytes, bytes], keyspace: int = 200) -> None:
    assert contents(db) == model
    for k in range(keyspace):
        key = b"k%04d" % k
        assert db.get(key) == model.get(key), key


# ---- long randomized run against the oracle


@pytest.mark.parametrize("seed", range(5))
def test_10k_random_ops_match_the_oracle_with_reopens(seed):
    storage = SimStorage()
    db = AtlasDB(storage, TINY)
    model: dict[bytes, bytes] = {}
    rng = random.Random(seed)
    flushes = 0
    for i in range(10_000):
        op = op_at(seed, i)
        run(db, op)
        apply(model, op)
        if i % 997 == 0:
            check_matches(db, model)
            lo, hi = sorted((b"k%04d" % rng.randrange(200), b"k%04d" % rng.randrange(200)))
            assert list(db.scan(lo, hi)) == sorted((k, v) for k, v in model.items() if lo <= k < hi)
        if i % 2500 == 2499:
            flushes += db.metrics["flushes"]
            db.close()
            db = AtlasDB(storage, TINY)
    check_matches(db, model)
    assert flushes > 50
    db.close()


# ---- recovery


@pytest.mark.parametrize("sync", [True, False])
def test_reopen_on_disk_recovers_everything(tmp_path, sync):
    opts = Options(sync_every_write=sync, memtable_bytes=2000)
    with AtlasDB(tmp_path, opts) as db:
        for i in range(500):
            run(db, op_at(1, i))
    with AtlasDB(tmp_path, opts) as db:
        check_matches(db, model_after(1, 500))


def test_seqno_is_never_reused_after_reopen():
    storage = SimStorage()
    with AtlasDB(storage, TINY) as db:
        for i in range(100):
            run(db, op_at(2, i))
        last = db.last_seqno
    with AtlasDB(storage, TINY) as db:
        assert db.last_seqno == last
        db.put(b"x", b"y")
        assert db.last_seqno == last + 1


def test_reopen_leaves_only_live_files():
    storage = SimStorage()
    with AtlasDB(storage, TINY) as db:
        for i in range(300):
            run(db, op_at(3, i))
    with AtlasDB(storage, TINY) as db:
        live = {r.name for r in db._version.files()}
    wals = [n for n in storage.list() if n.endswith(".wal")]
    segs = {n for n in storage.list() if n.endswith(".seg")}
    assert segs == live
    assert len(wals) == 1
    assert "MANIFEST.tmp" not in storage.list()


def test_second_open_of_the_same_directory_is_refused(tmp_path):
    with AtlasDB(tmp_path):
        with pytest.raises(StorageLockedError):
            AtlasDB(tmp_path)
    AtlasDB(tmp_path).close()  # the lock is released on close


def test_corrupt_record_in_the_middle_of_a_wal_refuses_to_open():
    storage = SimStorage()
    db = AtlasDB(storage, Options(memtable_bytes=10**9))
    for i in range(20):
        db.put(b"k%d" % i, b"v" * 20)
    db.close()
    wal = next(n for n in storage.list() if n.endswith(".wal"))
    data = bytearray(storage.read(wal))
    data[len(data) // 2] ^= 0xFF
    storage.truncate(wal, 0)
    f = storage.open_append(wal)
    f.append(bytes(data))
    f.close()
    with pytest.raises(CorruptionError):
        AtlasDB(storage)


def test_corrupt_segment_is_detected_not_returned():
    storage = SimStorage()
    with AtlasDB(storage, Options(memtable_bytes=300, bloom_bits_per_key=0)) as db:
        for i in range(50):
            db.put(b"k%03d" % i, b"value-%03d" % i)
        db.flush()
        seg = db._version.files()[0].name
    data = bytearray(storage.read(seg))
    data[20] ^= 0x01  # inside the first data block
    storage.truncate(seg, 0)
    f = storage.open_append(seg)
    f.append(bytes(data))
    f.close()
    with AtlasDB(storage) as db:
        with pytest.raises(CorruptionError):
            list(db.scan())


# ---- failure policy


@pytest.mark.parametrize("op", ["append", "sync"])
def test_io_error_moves_store_to_failed_and_reopen_recovers(op):
    storage = SimStorage()
    db = AtlasDB(storage, Options(memtable_bytes=10**9))
    db.put(b"a", b"1")
    storage.fail(op)
    with pytest.raises(OSError):
        db.put(b"b", b"2")
    assert db.state is State.FAILED
    with pytest.raises(DBFailedError):
        db.put(b"c", b"3")
    assert db.get(b"a") == b"1"  # reads still work
    db.close()
    with pytest.raises(StoreClosedError):
        db.get(b"a")
    with AtlasDB(storage) as db:
        assert db.get(b"a") == b"1"
        assert db.get(b"c") is None
        db.put(b"d", b"4")


def test_scan_is_point_in_time_across_flushes():
    db = AtlasDB(SimStorage(), TINY)
    for i in range(50):
        db.put(b"k%03d" % i, b"old")
    it = db.scan()
    for i in range(50):
        db.put(b"k%03d" % i, b"new" * 10)  # forces several flushes mid-scan
    db.delete(b"k000")
    assert all(v == b"old" for _, v in it)
    db.close()


# ---- simulated power loss at every storage call (ADR 0005, F2)


def crash_and_check(seed: int, n_ops: int, fail_at: int, opts: Options) -> None:
    storage = SimStorage()
    db = AtlasDB(storage, opts)
    storage.fail_any(fail_at)
    acked = 0
    try:
        for i in range(n_ops):
            run(db, op_at(seed, i))
            acked = i + 1
    except (OSError, DBFailedError):
        pass
    after = storage.crash(random.Random(seed * 7919 + fail_at))
    with AtlasDB(after, opts) as recovered:
        got = contents(recovered)
        # every acknowledged op is present; the op in flight may or may not be
        allowed = [model_after(seed, acked)]
        if acked < n_ops:
            allowed.append(model_after(seed, acked + 1))
        assert got in allowed, f"fail_at={fail_at} acked={acked}"
        assert recovered.last_seqno >= acked


def count_mutating_calls(seed: int, n_ops: int, opts: Options) -> int:
    storage = SimStorage()
    db = AtlasDB(storage, opts)
    start = storage.calls["mutating"]
    for i in range(n_ops):
        run(db, op_at(seed, i))
    return storage.calls["mutating"] - start


SIM_OPTS = Options(memtable_bytes=400, block_bytes=96)


@pytest.mark.parametrize("seed", range(3))
def test_crash_at_every_storage_call_loses_no_acknowledged_write(seed):
    n_ops = 60
    total = count_mutating_calls(seed, n_ops, SIM_OPTS)
    assert total > 200  # the workload must flush several times
    for fail_at in range(1, total + 1):
        crash_and_check(seed, n_ops, fail_at, SIM_OPTS)


@pytest.mark.parametrize("seed", range(20))
def test_crash_during_recovery_is_idempotent(seed):
    storage = SimStorage()
    db = AtlasDB(storage, SIM_OPTS)
    for i in range(40):
        run(db, op_at(seed, i))
    expected = model_after(seed, 40)
    storage = storage.crash(random.Random(seed))
    for attempt in range(1, 30):  # crash at successive steps of recovery
        storage.fail_any(attempt)
        try:
            AtlasDB(storage, SIM_OPTS).close()
            storage.clear_faults()
            break
        except OSError:
            storage = storage.crash(random.Random(seed + attempt))
    with AtlasDB(storage, SIM_OPTS) as db:
        assert contents(db) == expected


# ---- real filesystem smoke test


def test_on_disk_files_are_named_and_listed(tmp_path):
    with AtlasDB(tmp_path, Options(memtable_bytes=500)) as db:
        for i in range(200):
            db.put(b"k%03d" % i, b"v" * 10)
        db.flush()
        name = segment_name(db._version.files()[0].number)
    assert name in OsStorage(tmp_path).list()


@pytest.mark.parametrize("seed", range(30))
def test_power_loss_without_sync_keeps_a_prefix_with_no_gaps(seed):
    opts = Options(sync_every_write=False, memtable_bytes=400, block_bytes=96)
    storage = SimStorage()
    db = AtlasDB(storage, opts)
    n_ops = 80
    for i in range(n_ops):
        run(db, op_at(seed, i))
    with AtlasDB(storage.crash(random.Random(seed)), opts) as recovered:
        got = contents(recovered)
    prefixes = [model_after(seed, j) for j in range(n_ops + 1)]
    assert got in prefixes, "recovered state is not the result of any prefix of the ops"


def test_stats_always_reports_every_counter():
    with AtlasDB(SimStorage()) as db:
        stats = db.stats()
    for name in ("flushes", "compactions", "write_amplification", "files_per_level", "bloom_negatives"):
        assert name in stats
    assert stats["compactions"] == 0
