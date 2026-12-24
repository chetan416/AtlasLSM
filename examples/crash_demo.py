"""Atlas demo: kill a writer with SIGKILL, reopen, show nothing acknowledged was lost.

    python examples/crash_demo.py

Part 1 runs a deterministic workload in a child process and kills it mid-flight,
several times. After each kill the store is reopened and compared with what the
workload must contain: every acknowledged operation, and possibly the one in flight.
Part 2 prints a compaction trace: the files per level as data flows down the tree.
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
import time

from atlas import AtlasDB, Options
from atlas.testing.workload import model_after


def run_and_kill(path: str, seed: int, start: int, seconds: float) -> int:
    proc = subprocess.Popen(
        [sys.executable, "-m", "atlas.testing.engine_worker", path, str(seed), str(start), "sync"],
        stdout=subprocess.PIPE,
    )
    assert proc.stdout.readline() == b"READY\n"
    time.sleep(seconds)
    proc.kill()
    out = proc.stdout.read()
    proc.wait()
    proc.stdout.close()
    acks = [int(line) for line in out.split(b"\n")[:-1]]  # only complete lines count
    return acks[-1] if acks else start


def crash_demo() -> None:
    print("Part 1: SIGKILL and recovery (sync on every write)\n")
    seed, applied = 7, 0
    with tempfile.TemporaryDirectory() as path:
        for cycle in range(1, 6):
            acked = run_and_kill(path, seed, applied, 0.4)
            with AtlasDB(path) as db:
                got = dict(db.scan())
                files = db.stats()["files_per_level"]
            if got == model_after(seed, acked):
                outcome, applied = "exactly the acknowledged ops", acked
            elif got == model_after(seed, acked + 1):
                outcome, applied = "acknowledged ops + the one in flight", acked + 1
            else:
                raise SystemExit(f"cycle {cycle}: ACKNOWLEDGED WRITES LOST")
            print(f"  kill {cycle}: {acked:6d} ops acknowledged -> reopened: {outcome}; "
                  f"{len(got)} live keys, files per level {files}")
    print("\n  No acknowledged write was lost.\n")


def compaction_trace() -> None:
    print("Part 2: compaction trace\n")
    opts = Options(sync_every_write=False, memtable_bytes=64 * 1024, target_file_bytes=64 * 1024,
                   level_base_bytes=256 * 1024, level_size_ratio=4)
    with tempfile.TemporaryDirectory() as path, AtlasDB(path, opts) as db:
        for i in range(60_000):
            db.put(b"key%08d" % ((i * 7919) % 30_000), b"v" * 60)
            if (i + 1) % 6000 == 0:
                stats = db.stats()
                print(f"  after {i + 1:6d} puts: {stats['compactions']:3d} compactions, "
                      f"files per level {stats['files_per_level']}, "
                      f"write amp {stats['write_amplification']:.1f}")
        db.compact_all()
        stats = db.stats()
        print(f"\n  compact_all(): files per level {stats['files_per_level']}, "
              f"space amp {db.space_amplification():.2f}")


if __name__ == "__main__":
    crash_demo()
    compaction_trace()
