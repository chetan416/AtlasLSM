from __future__ import annotations

import random
import re
from pathlib import Path

import pytest

from atlas.storage import OsStorage, SimCrashedError, SimStorage, Storage


@pytest.fixture(params=["os", "sim"])
def storage(request, tmp_path) -> Storage:
    return OsStorage(tmp_path) if request.param == "os" else SimStorage()


# ---- both implementations must behave the same


def test_append_read_roundtrip(storage):
    f = storage.open_append("a.log")
    f.append(b"hello ")
    f.append(b"world")
    f.sync()
    f.close()
    assert storage.read("a.log") == b"hello world"


def test_open_append_continues_at_end(storage):
    f = storage.open_append("a.log")
    f.append(b"one")
    f.close()
    f = storage.open_append("a.log")
    f.append(b"two")
    f.close()
    assert storage.read("a.log") == b"onetwo"


def test_list_exists_rename_remove(storage):
    for name in ("b", "a"):
        storage.open_append(name).close()
    assert storage.list() == ["a", "b"]
    storage.rename("a", "c")
    assert storage.list() == ["b", "c"]
    assert not storage.exists("a") and storage.exists("c")
    storage.remove("b")
    storage.sync_dir()
    assert storage.list() == ["c"]


def test_rename_replaces_target(storage):
    for name, data in (("new", b"N"), ("cur", b"C")):
        f = storage.open_append(name)
        f.append(data)
        f.close()
    storage.rename("new", "cur")
    assert storage.list() == ["cur"]
    assert storage.read("cur") == b"N"


def test_truncate(storage):
    f = storage.open_append("a")
    f.append(b"abcdef")
    f.close()
    storage.truncate("a", 2)
    assert storage.read("a") == b"ab"


def test_missing_file_raises(storage):
    with pytest.raises(FileNotFoundError):
        storage.read("missing")
    with pytest.raises(FileNotFoundError):
        storage.remove("missing")


@pytest.mark.parametrize("bad", ["", ".", "..", "a/b", "../x", "a\0b"])
def test_names_must_be_plain_file_names(storage, bad):
    with pytest.raises(ValueError):
        storage.open_append(bad)


# ---- SimStorage: crash model


def _write(storage: SimStorage, name: str, data: bytes, *, sync: bool) -> None:
    f = storage.open_append(name)
    f.append(data)
    if sync:
        f.sync()
    f.close()


def test_crash_keeps_synced_data_and_dir_entries():
    for seed in range(50):
        s = SimStorage()
        _write(s, "a", b"durable", sync=True)
        s.sync_dir()
        after = s.crash(random.Random(seed))
        assert after.read("a") == b"durable"


def test_crash_keeps_a_prefix_of_unsynced_appends():
    seen = set()
    for seed in range(200):
        s = SimStorage()
        _write(s, "a", b"SYNCED", sync=True)
        s.sync_dir()
        _write(s, "a", b"0123456789", sync=False)
        data = s.crash(random.Random(seed)).read("a")
        assert data.startswith(b"SYNCED")
        assert b"SYNCED0123456789".startswith(data)
        seen.add(len(data))
    assert len(seen) > 5, "crash should produce many different torn lengths"


def test_unsynced_create_can_be_lost():
    outcomes = set()
    for seed in range(50):
        s = SimStorage()
        _write(s, "a", b"data", sync=True)  # data synced, directory entry not
        outcomes.add(s.crash(random.Random(seed)).exists("a"))
    assert outcomes == {True, False}


def test_unsynced_rename_is_all_or_nothing():
    outcomes = set()
    for seed in range(50):
        s = SimStorage()
        _write(s, "tmp", b"new", sync=True)
        _write(s, "cur", b"old", sync=True)
        s.sync_dir()
        s.rename("tmp", "cur")
        after = s.crash(random.Random(seed))
        state = (tuple(after.list()), after.read("cur"))
        assert state in {(("cur", "tmp"), b"old"), (("cur",), b"new")}
        outcomes.add(state)
    assert len(outcomes) == 2


def test_crashed_storage_and_handles_are_unusable():
    s = SimStorage()
    f = s.open_append("a")
    s.crash(random.Random(0))
    with pytest.raises(SimCrashedError):
        f.append(b"x")
    with pytest.raises(SimCrashedError):
        s.list()


def test_crash_is_reproducible_from_seed():
    def run(seed):
        s = SimStorage()
        for i in range(5):
            _write(s, f"f{i}", bytes(range(20)), sync=i % 2 == 0)
        after = s.crash(random.Random(seed))
        return {name: after.read(name) for name in after.list()}

    assert run(7) == run(7)


# ---- SimStorage: fault injection


def test_injected_sync_failure_hits_only_the_nth_call():
    s = SimStorage()
    f = s.open_append("a")
    s.fail("sync", nth=2)
    f.sync()
    with pytest.raises(OSError):
        f.sync()
    f.sync()
    assert s.calls["sync"] == 3


def test_injected_short_append_writes_a_prefix_then_raises():
    s = SimStorage()
    f = s.open_append("a")
    s.fail("append", keep=3)
    with pytest.raises(OSError):
        f.append(b"abcdef")
    assert s.read("a") == b"abc"


# ---- the storage seam: no other module may touch the filesystem

FORBIDDEN = re.compile(
    r"\bos\.(open|write|read|fsync|ftruncate|replace|rename|remove|unlink|scandir|listdir"
    r"|makedirs|mkdir)\b|\bopen\(|\bfcntl\b|\bPath\(|\bshutil\b|\bread_bytes\b|\bwrite_bytes\b"
)
PACKAGE = Path(__file__).resolve().parent.parent / "src" / "atlas"
ALLOWED = {PACKAGE / "storage.py"}


def test_only_storage_touches_the_filesystem():
    offenders = []
    for path in PACKAGE.rglob("*.py"):
        if path in ALLOWED or "testing" in path.relative_to(PACKAGE).parts:
            continue
        for lineno, line in enumerate(path.read_text().splitlines(), start=1):
            code = line.split("#", 1)[0]
            if FORBIDDEN.search(code):
                offenders.append(f"{path.relative_to(PACKAGE)}:{lineno}: {line.strip()}")
    assert not offenders, "file I/O outside atlas.storage:\n" + "\n".join(offenders)
