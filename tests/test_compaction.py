from __future__ import annotations

import random

import pytest

from atlas.codec import Kind, WalEntry
from atlas.compaction import compacted_versions
from atlas.engine import AtlasDB
from atlas.options import Options
from atlas.storage import SimStorage
from atlas.testing.workload import Op, apply, model_after, op_at, run

# Small sizes so data moves through L0 -> L1 -> L2 -> L3 within a few thousand ops.
DEEP = Options(
    memtable_bytes=500, block_bytes=128, target_file_bytes=1500,
    l0_compaction_trigger=2, level_base_bytes=3000, level_size_ratio=3, max_levels=5,
)


def contents(db: AtlasDB) -> dict[bytes, bytes]:
    return dict(db.scan())


# ---- the keep/drop rule, in isolation


def v(seq: int, kind: Kind = Kind.PUT) -> WalEntry:
    return WalEntry(seq, kind, b"k", b"" if kind is Kind.DELETE else b"v%d" % seq)


def test_only_the_newest_version_survives_without_snapshots():
    assert compacted_versions([v(9), v(5), v(2)], [], drop_tombstones=False) == [v(9)]


def test_each_snapshot_keeps_the_version_it_sees():
    versions = [v(9), v(7), v(5), v(2)]
    assert compacted_versions(versions, [6], drop_tombstones=False) == [v(9), v(5)]
    assert compacted_versions(versions, [2, 6, 8], drop_tombstones=False) == [v(9), v(7), v(5), v(2)]


def test_tombstone_dropped_only_at_the_bottom():
    versions = [v(9, Kind.DELETE), v(5)]
    assert compacted_versions(versions, [], drop_tombstones=False) == [v(9, Kind.DELETE)]
    assert compacted_versions(versions, [], drop_tombstones=True) == []


def test_tombstone_above_a_snapshot_version_is_kept():
    # A snapshot at 6 sees v5; dropping the tombstone would resurrect v5 for "now".
    versions = [v(9, Kind.DELETE), v(5)]
    assert compacted_versions(versions, [6], drop_tombstones=True) == [v(9, Kind.DELETE), v(5)]


# ---- resurrection hunt: heavy deletes, constant compaction


def delete_heavy_op(seed: int, i: int) -> Op:
    rng = random.Random(seed * 7_000_003 + i)
    key = b"k%03d" % rng.randrange(150)
    if rng.random() < 0.5:
        return Op("delete", key)
    return Op("put", key, bytes([rng.randrange(256)]) * rng.randrange(60))


@pytest.mark.parametrize("seed", range(12))
def test_no_resurrection_under_heavy_deletes(seed):
    storage = SimStorage()
    db = AtlasDB(storage, DEEP)
    model: dict[bytes, bytes] = {}
    for i in range(4000):
        op = delete_heavy_op(seed, i)
        run(db, op)
        apply(model, op)
        if i % 400 == 399:
            assert contents(db) == model, f"seed={seed} i={i}"
            for k in range(150):
                assert db.get(b"k%03d" % k) == model.get(b"k%03d" % k)
            db.check_invariants()
        if i % 1500 == 1499:
            db.close()
            db = AtlasDB(storage, DEEP)
    assert db.stats()["compactions"] > 0
    assert contents(db) == model
    db.check_invariants()
    db.close()


def test_data_reaches_deeper_levels():
    db = AtlasDB(SimStorage(), DEEP)
    for i in range(6000):
        run(db, op_at(4, i, keyspace=2000))
    files = db.stats()["files_per_level"]
    assert sum(files[2:]) > 0, files
    db.check_invariants()
    assert contents(db) == model_after(4, 6000, keyspace=2000)
    db.close()


# ---- bounded resources


def test_l0_stays_below_trigger_and_file_count_is_bounded():
    db = AtlasDB(SimStorage(), DEEP)
    for i in range(8000):
        run(db, op_at(5, i, keyspace=300))
        assert len(db._version.levels[0]) < DEEP.l0_compaction_trigger
    no_compaction = AtlasDB(SimStorage(), Options(**{**_opts(DEEP), "compaction": False}))
    for i in range(8000):
        run(no_compaction, op_at(5, i, keyspace=300))
    assert sum(db.stats()["files_per_level"]) * 5 < sum(no_compaction.stats()["files_per_level"])
    assert db.space_amplification() < no_compaction.space_amplification()
    db.close()
    no_compaction.close()


def test_deleting_everything_then_compact_all_reclaims_the_space():
    db = AtlasDB(SimStorage(), DEEP)
    for i in range(1000):
        db.put(b"k%04d" % i, b"x" * 50)
    for i in range(1000):
        db.delete(b"k%04d" % i)
    db.put(b"survivor", b"y")
    db.compact_all()
    assert contents(db) == {b"survivor": b"y"}
    files = db._version.files()
    assert sum(f.meta.entries for f in files) == 1  # every tombstone and dead value is gone
    assert all(f in db._version.levels[-1] for f in files)
    db.check_invariants()
    db.close()


def test_compact_all_with_nothing_to_do():
    db = AtlasDB(SimStorage(), DEEP)
    db.compact_all()
    db.put(b"a", b"1")
    db.compact_all()
    db.compact_all()
    assert contents(db) == {b"a": b"1"}
    db.close()


def _opts(o: Options) -> dict:
    return {f: getattr(o, f) for f in o.__dataclass_fields__}


@pytest.mark.parametrize("seed", range(3))
def test_results_identical_with_and_without_compaction(seed):
    results = []
    for compact in (True, False):
        db = AtlasDB(SimStorage(), Options(**{**_opts(DEEP), "compaction": compact}))
        for i in range(3000):
            run(db, op_at(seed, i))
        results.append((contents(db), [db.get(b"k%04d" % k) for k in range(200)]))
        db.close()
    assert results[0] == results[1]


def test_scan_open_across_compactions_still_reads_old_files():
    db = AtlasDB(SimStorage(), DEEP)
    for i in range(500):
        db.put(b"k%04d" % i, b"old")
    it = db.scan()
    first = next(it)
    for i in range(3000):
        db.put(b"k%04d" % (i % 500), b"new")  # compactions delete the files `it` reads
    assert db.stats()["compactions"] > 3
    rest = list(it)
    assert [first] + rest == [(b"k%04d" % i, b"old") for i in range(500)]
    db.close()


# ---- crash at every storage call during compaction-heavy work


def test_crash_at_every_storage_call_with_compaction():
    seed, n_ops = 11, 70
    opts = Options(**{**_opts(DEEP), "memtable_bytes": 300})
    probe = SimStorage()
    db = AtlasDB(probe, opts)
    start = probe.calls["mutating"]
    for i in range(n_ops):
        run(db, op_at(seed, i))
    assert db.stats()["compactions"] >= 3
    total = probe.calls["mutating"] - start
    for fail_at in range(1, total + 1):
        storage = SimStorage()
        db = AtlasDB(storage, opts)
        storage.fail_any(fail_at)
        acked = 0
        try:
            for i in range(n_ops):
                run(db, op_at(seed, i))
                acked = i + 1
        except Exception:
            pass
        after = storage.crash(random.Random(fail_at))
        with AtlasDB(after, opts) as recovered:
            got = contents(recovered)
            recovered.check_invariants()
        allowed = [model_after(seed, acked)] + ([model_after(seed, acked + 1)] if acked < n_ops else [])
        assert got in allowed, f"fail_at={fail_at} acked={acked}"
