from __future__ import annotations

import gc
import random

import pytest

from atlas.api import StoreClosedError
from atlas.engine import AtlasDB
from atlas.options import Options
from atlas.storage import SimStorage
from atlas.testing.workload import apply, op_at, run

DEEP = Options(
    memtable_bytes=500, block_bytes=128, target_file_bytes=1500,
    l0_compaction_trigger=2, level_base_bytes=3000, level_size_ratio=3, max_levels=5,
)


def test_snapshot_reads_are_stable_across_writes_flushes_and_compactions():
    db = AtlasDB(SimStorage(), DEEP)
    for i in range(300):
        db.put(b"k%03d" % i, b"v1")
    snap = db.snapshot()
    for round_ in range(5):
        for i in range(300):
            if i % 3 == 0:
                db.delete(b"k%03d" % i)
            else:
                db.put(b"k%03d" % i, b"v%d" % (round_ + 2))
    db.compact_all()
    assert db.stats()["compactions"] > 3
    assert snap.get(b"k000") == b"v1"
    assert dict(snap.scan()) == {b"k%03d" % i: b"v1" for i in range(300)}
    assert list(snap.scan(b"k010", b"k013")) == [(b"k%03d" % i, b"v1") for i in (10, 11, 12)]
    assert db.get(b"k000") is None and db.get(b"k001") == b"v6"
    snap.release()
    db.close()


def test_released_snapshot_lets_compaction_collect_old_versions():
    db = AtlasDB(SimStorage(), DEEP)
    for i in range(200):
        db.put(b"k%03d" % i, b"old")
    snap = db.snapshot()
    for i in range(200):
        db.put(b"k%03d" % i, b"new")
    db.compact_all()
    held = sum(f.meta.entries for f in db._version.files())
    assert held == 400  # both versions kept for the snapshot
    snap.release()
    db.compact_all()
    assert sum(f.meta.entries for f in db._version.files()) == 200
    db.close()


def test_snapshot_holds_a_deleted_value_until_released():
    db = AtlasDB(SimStorage(), DEEP)
    db.put(b"a", b"1")
    with db.snapshot() as snap:
        db.delete(b"a")
        db.compact_all()
        assert snap.get(b"a") == b"1"
        assert db.get(b"a") is None
    db.compact_all()
    assert sum(f.meta.entries for f in db._version.files()) == 0
    db.close()


def test_forgotten_snapshot_is_released_by_garbage_collection():
    db = AtlasDB(SimStorage(), DEEP)
    db.put(b"a", b"1")
    db.snapshot()  # dropped immediately
    gc.collect()
    assert db.stats()["live_snapshots"] == 0
    db.close()


def test_snapshot_lifecycle_errors():
    db = AtlasDB(SimStorage())
    snap = db.snapshot()
    snap.release()
    snap.release()  # idempotent
    with pytest.raises(ValueError):
        snap.get(b"a")
    snap2 = db.snapshot()
    db.close()
    with pytest.raises(StoreClosedError):
        snap2.get(b"a")


@pytest.mark.parametrize("seed", range(10))
def test_random_snapshots_match_a_versioned_oracle(seed):
    """Interleave writes with acquiring, reading and releasing snapshots."""
    rng = random.Random(seed)
    db = AtlasDB(SimStorage(), DEEP)
    model: dict[bytes, bytes] = {}
    live: list[tuple[object, dict[bytes, bytes]]] = []  # (snapshot, model at that time)
    for i in range(3000):
        op = op_at(seed, i)
        run(db, op)
        apply(model, op)
        r = rng.random()
        if r < 0.01:
            live.append((db.snapshot(), dict(model)))
        elif r < 0.015 and live:
            snap, _ = live.pop(rng.randrange(len(live)))
            snap.release()
        if i % 250 == 249:
            for snap, frozen in live:
                assert dict(snap.scan()) == frozen, f"seed={seed} i={i} seq={snap.seqno}"
                key = b"k%04d" % rng.randrange(200)
                assert snap.get(key) == frozen.get(key)
            assert dict(db.scan()) == model
            db.check_invariants()
    assert db.stats()["compactions"] > 0
    for snap, frozen in live:
        assert dict(snap.scan()) == frozen
    db.close()
