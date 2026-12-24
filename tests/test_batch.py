"""WriteBatch: many ops, one WAL append and one sync (group commit)."""
from __future__ import annotations

import random

import pytest

from atlas.engine import AtlasDB, DBFailedError, WriteBatch
from atlas.options import Options
from atlas.storage import SimStorage
from atlas.testing.workload import Op, apply, model_after, op_at

SMALL = Options(memtable_bytes=600, block_bytes=128, l0_compaction_trigger=2,
                level_base_bytes=3000, target_file_bytes=1500, max_levels=5)


def batch_of(ops: list[Op]) -> WriteBatch:
    b = WriteBatch()
    for op in ops:
        if op.kind == "put":
            b.put(op.key, op.value)
        else:
            b.delete(op.key)
    return b


def test_batch_applies_ops_in_order():
    with AtlasDB(SimStorage()) as db:
        db.write(WriteBatch().put(b"a", b"1").put(b"b", b"2").delete(b"a").put(b"a", b"3"))
        assert dict(db.scan()) == {b"a": b"3", b"b": b"2"}
        assert db.last_seqno == 4


def test_batch_costs_one_sync():
    storage = SimStorage()
    with AtlasDB(storage, Options(memtable_bytes=10**9)) as db:
        before = storage.calls["sync"]
        db.write(batch_of([op_at(1, i) for i in range(100)]))
        assert storage.calls["sync"] - before == 1
        before = storage.calls["sync"]
        for i in range(100, 110):
            op = op_at(1, i)
            db.put(op.key, op.value) if op.kind == "put" else db.delete(op.key)
        assert storage.calls["sync"] - before == 10


def test_invalid_op_is_rejected_when_added_and_nothing_is_written():
    with AtlasDB(SimStorage()) as db:
        batch = WriteBatch().put(b"a", b"1")
        with pytest.raises(ValueError):
            batch.put(b"", b"x")
        with pytest.raises(TypeError):
            batch.delete("str-key")
        assert db.get(b"a") is None  # nothing reaches the store until write()


def test_empty_batch_is_a_no_op():
    with AtlasDB(SimStorage()) as db:
        db.write(WriteBatch())
        assert db.last_seqno == 0


@pytest.mark.parametrize("seed", range(5))
def test_random_batches_match_the_oracle_across_flushes_and_reopens(seed):
    rng = random.Random(seed)
    storage = SimStorage()
    db = AtlasDB(storage, SMALL)
    model: dict[bytes, bytes] = {}
    i = 0
    compactions = 0
    for round_ in range(300):
        ops = [op_at(seed, i + j) for j in range(rng.randint(1, 40))]
        i += len(ops)
        db.write(batch_of(ops))
        for op in ops:
            apply(model, op)
        if round_ % 75 == 74:
            compactions += db.stats()["compactions"]
            db.close()
            db = AtlasDB(storage, SMALL)
            assert dict(db.scan()) == model
    assert dict(db.scan()) == model
    assert compactions > 0
    db.check_invariants()
    db.close()


def test_failed_batch_moves_store_to_failed():
    storage = SimStorage()
    db = AtlasDB(storage)
    storage.fail("sync")
    with pytest.raises(OSError):
        db.write(WriteBatch().put(b"a", b"1").put(b"b", b"2"))
    with pytest.raises(DBFailedError):
        db.write(WriteBatch().put(b"c", b"3"))
    db.close()


def test_crash_at_every_storage_call_keeps_acked_batches_and_a_prefix_of_the_next():
    seed, sizes = 3, [5, 1, 12, 7, 20, 3, 9, 15, 2, 11]  # 85 ops in 10 batches
    opts = Options(memtable_bytes=400, block_bytes=96)

    def workload(db: AtlasDB) -> int:
        """Returns the number of ops acknowledged before an error stopped it."""
        done = 0
        try:
            for size in sizes:
                db.write(batch_of([op_at(seed, done + j) for j in range(size)]))
                done += size
        except (OSError, DBFailedError):
            pass
        return done

    probe = SimStorage()
    start = probe.calls["mutating"]
    assert workload(AtlasDB(probe, opts)) == sum(sizes)
    total = probe.calls["mutating"] - start
    for fail_at in range(1, total + 1):
        storage = SimStorage()
        db = AtlasDB(storage, opts)
        storage.fail_any(fail_at)
        acked = workload(db)
        in_flight = next((s for s in sizes if sum(sizes[: sizes.index(s)]) == acked), 0)
        with AtlasDB(storage.crash(random.Random(fail_at)), opts) as recovered:
            got = dict(recovered.scan())
        allowed = [model_after(seed, acked + k) for k in range(in_flight + 1)]
        assert got in allowed, f"fail_at={fail_at} acked={acked}"
