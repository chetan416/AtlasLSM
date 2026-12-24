"""Child process for engine crash tests: runs a deterministic workload on AtlasDB forever.

Usage: python -m atlas.testing.engine_worker <db_dir> <seed> <start_op> <sync|nosync>

Prints READY once the store is open, then the number of completed ops ("<i+1>\\n")
after each op returns. A tiny memtable makes flushes and compactions happen constantly,
so kills land in the middle of them too.
"""
from __future__ import annotations

import sys

from atlas.engine import AtlasDB
from atlas.options import Options
from atlas.testing.workload import op_at, run

WORKER_OPTIONS = dict(memtable_bytes=2000, block_bytes=256, l0_compaction_trigger=3,
                      level_base_bytes=8000, target_file_bytes=4000)


def main() -> None:
    path, seed, start, mode = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
    db = AtlasDB(path, Options(sync_every_write=(mode == "sync"), **WORKER_OPTIONS))
    out = sys.stdout
    out.write("READY\n")
    out.flush()
    i = start
    while True:  # runs until the parent kills us
        run(db, op_at(seed, i))
        out.write(f"{i + 1}\n")  # ack: ops [0, i] are done
        out.flush()
        i += 1


if __name__ == "__main__":
    main()
