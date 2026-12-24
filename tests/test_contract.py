import pytest
from hypothesis import given, strategies as st

import atexit
import shutil
import tempfile

from atlas.api import MAX_KEY_SIZE, StoreClosedError
from atlas.engine import AtlasDB
from atlas.options import Options
from atlas.reference import ReferenceStore
from atlas.storage import SimStorage

_TMP = tempfile.mkdtemp(prefix="atlas-contract-")
atexit.register(shutil.rmtree, _TMP, ignore_errors=True)


def atlas_on_disk():
    return AtlasDB(tempfile.mkdtemp(dir=_TMP))


def atlas_tiny_memtable():
    """Flushes every few writes, so reads constantly merge memtable and segments."""
    return AtlasDB(SimStorage(), Options(memtable_bytes=200, block_bytes=64))


def atlas_no_bloom():
    return AtlasDB(SimStorage(), Options(memtable_bytes=200, bloom_bits_per_key=0))


# Every implementation is listed here and must pass everything.
FACTORIES = [ReferenceStore, atlas_on_disk, atlas_tiny_memtable, atlas_no_bloom]
impls = pytest.mark.parametrize("factory", FACTORIES, ids=lambda f: f.__name__)

@impls
def test_get_missing_returns_none(factory):
    with factory() as s:
        assert s.get(b"a") is None

@impls
def test_overwrite_last_write_wins(factory):
    with factory() as s:
        s.put(b"a", b"1")
        s.put(b"a", b"2")
        assert s.get(b"a") == b"2"

@impls
def test_empty_value_is_not_missing(factory):
    with factory() as s:
        s.put(b"a", b"")
        assert s.get(b"a") == b""

@impls
def test_delete_hides_key_and_is_idempotent(factory):
    with factory() as s:
        s.put(b"a", b"1")
        s.delete(b"a")
        s.delete(b"a")
        s.delete(b"never-existed")
        assert s.get(b"a") is None

@impls
def test_scan_sorted_and_half_open(factory):
    with factory() as s:
        for k in [b"c", b"a", b"d", b"b"]:
            s.put(k, k.upper())
        assert [k for k, _ in s.scan()] == [b"a", b"b", b"c", b"d"]
        assert [k for k, _ in s.scan(b"b", b"d")] == [b"b", b"c"]
        assert list(s.scan(b"d", b"b")) == []

@impls
def test_scan_is_point_in_time(factory):
    with factory() as s:
        s.put(b"a", b"1")
        it = s.scan()
        s.put(b"b", b"2")
        s.delete(b"a")
        assert list(it) == [(b"a", b"1")]

@impls
@pytest.mark.parametrize(
    "bad_key", [b"", "a", bytearray(b"a"), b"x" * (MAX_KEY_SIZE + 1)],
    ids=["empty","str","bytearray", "too-long"],
)
def test_invalid_keys_rejected(factory, bad_key):
    with factory() as s:
        with pytest.raises((TypeError, ValueError)):
            s.put(bad_key, b"v")

@impls
def test_closed_store_rejects_operations(factory):
    s = factory()
    s.close()
    s.close() #idempotent
    for op in (lambda: s.get(b"a"), lambda: s.put(b"a", b"1"),
               lambda: s.delete(b"a"), lambda: s.scan()):
        with pytest.raises(StoreClosedError):
            op()

KEYS = st.binary(min_size=1, max_size=4)
OPS = st.lists(st.tuples(st.sampled_from(["put", "delete"]), KEYS, st.binary(max_size=0)))

@impls
@given(ops=OPS)
def test_random_ops_match_dict_model(factory, ops):
    model: dict[bytes, bytes] = {}
    with factory() as s:
        for op, k, v in ops:
            if op == "put":
                s.put(k,v)
                model[k] = v
            else:
                s.delete(k)
                model.pop(k, None)
        scanned = list(s.scan())
        assert scanned == sorted(model.items())
        for k, v in model.items():
            assert s.get(k) == v
