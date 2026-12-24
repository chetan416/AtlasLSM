"""Process-crash tests. These prove no acknowledged write is lost to SIGKILL.

They do NOT test power loss: the kernel page cache survives a process kill.
"""
from __future__ import annotations

import os
import random
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from atlas.engine import AtlasDB
from atlas.storage import OsStorage
from atlas.testing.crash_worker import expected_entry
from atlas.testing.workload import model_after
from atlas.wal import TailStatus, WalReadResult, read_wal, truncate_wal

pytestmark = pytest.mark.crash

TRIALS = int(os.environ.get("ATLAS_CRASH_TRIALS", "25"))


def parse_acks(data: bytes) -> list[int]:
    """Only newline-terminated lines are acks; a trailing partial line was cut by the kill."""
    complete = data.split(b"\n")[:-1]
    return [int(line) for line in complete]


def run_and_kill(wal_path: Path, start: int, mode: str, rng: random.Random) -> list[int]:
    proc = subprocess.Popen(
        [sys.executable, "-m", "atlas.testing.crash_worker", str(wal_path), str(start), mode],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        ready = proc.stdout.readline()
        if ready != b"READY\n":
            proc.kill()
            proc.wait()
            pytest.fail(f"worker failed to start: {ready!r}\n{proc.stderr.read().decode()}")
        time.sleep(rng.uniform(0.002, 0.010))
        proc.kill()                    # SIGKILL: no cleanup, no flush, no finally blocks
        output = proc.stdout.read()    # drain every ack the child managed to send
        proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc.stdout.close()
        stderr = proc.stderr.read().decode()
        proc.stderr.close()

    assert proc.returncode == -signal.SIGKILL, (
        f"worker exited on its own (code {proc.returncode}):\n{stderr}"
    )
    acks = parse_acks(output)
    assert acks == list(range(start, start + len(acks))), "acks out of order"
    return acks


def verify_log(path: Path, last_ack: int) -> WalReadResult:
    result = read_wal(OsStorage(path.parent), path.name)
    assert result.status is not TailStatus.CORRUPT, "a process kill must never cause corruption"
    for i, entry in enumerate(result.entries, start=1):
        assert entry == expected_entry(i), f"entry {i} has wrong contents"
    n = len(result.entries)
    assert n >= last_ack, f"LOST ACKNOWLEDGED WRITES: log has {n}, last ack was {last_ack}"
    assert n <= last_ack + 1, f"log has {n} entries but only {last_ack} acks (impossible)"
    return result


@pytest.mark.parametrize("trial", range(TRIALS))
def test_kill_never_loses_acknowledged_writes(tmp_path, trial):
    path = tmp_path / "000001.wal"
    acks = run_and_kill(path, 1, "nosync", random.Random(trial))
    verify_log(path, acks[-1] if acks else 0)


@pytest.mark.parametrize("trial", range(3))
def test_kill_with_sync_enabled(tmp_path, trial):
    path = tmp_path / "000001.wal"
    acks = run_and_kill(path, 1, "sync", random.Random(1000 + trial))
    verify_log(path, acks[-1] if acks else 0)


def test_repeated_crash_and_recover_cycles(tmp_path):
    """Crash, recover (truncate torn tail), continue appending, crash again..."""
    rng = random.Random(42)
    path = tmp_path / "000001.wal"
    next_seqno = 1
    for _ in range(10):
        acks = run_and_kill(path, next_seqno, "nosync", rng)
        last_ack = acks[-1] if acks else next_seqno - 1
        result = verify_log(path, last_ack)
        truncate_wal(OsStorage(path.parent), path.name, result.valid_bytes)  # the recovery rule from ADR 0002
        next_seqno = len(result.entries) + 1
    final = read_wal(OsStorage(path.parent), path.name)
    assert final.status is TailStatus.CLEAN
    assert len(final.entries) == next_seqno - 1


def test_harness_detects_a_buffered_writer(tmp_path):
    """Test the test: a writer with a user-space buffer MUST be caught losing acked writes."""
    caught = 0
    for trial in range(10):
        path = tmp_path / f"{trial:06d}.wal"
        acks = run_and_kill(path, 1, "buffered", random.Random(trial))
        try:
            verify_log(path, acks[-1] if acks else 0)
        except AssertionError:
            caught += 1
    assert caught > 0, "harness failed to detect a writer that buffers in user space"


# ---- the whole engine: WAL, flushes and compactions under SIGKILL


def run_engine_and_kill(db_dir: Path, seed: int, start: int, rng: random.Random) -> int:
    """Run the engine worker from op `start`, kill it, return the number of acked ops."""
    proc = subprocess.Popen(
        [sys.executable, "-m", "atlas.testing.engine_worker", str(db_dir), str(seed), str(start), "nosync"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        ready = proc.stdout.readline()
        if ready != b"READY\n":
            proc.kill()
            proc.wait()
            pytest.fail(f"engine worker failed to start: {ready!r}\n{proc.stderr.read().decode()}")
        time.sleep(rng.uniform(0.005, 0.060))
        proc.kill()
        output = proc.stdout.read()
        proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc.stdout.close()
        stderr = proc.stderr.read().decode()
        proc.stderr.close()
    assert proc.returncode == -signal.SIGKILL, f"worker exited (code {proc.returncode}):\n{stderr}"
    acks = parse_acks(output)
    return acks[-1] if acks else start


def recovered_op_count(db_dir: Path, seed: int, acked: int) -> int:
    """Reopen the store; it must hold exactly `acked` or `acked + 1` ops. Return which."""
    with AtlasDB(db_dir) as db:
        got = dict(db.scan())
    if got == model_after(seed, acked):
        return acked
    if got == model_after(seed, acked + 1):
        return acked + 1
    pytest.fail(f"store matches neither {acked} nor {acked + 1} ops: acknowledged writes lost")


@pytest.mark.parametrize("trial", range(max(3, TRIALS // 5)))
def test_engine_kill_and_recover_cycles(tmp_path, trial):
    rng = random.Random(trial)
    applied = 0
    for _ in range(6):
        acked = run_engine_and_kill(tmp_path, trial, applied, rng)
        applied = recovered_op_count(tmp_path, trial, acked)
    assert applied > 0
