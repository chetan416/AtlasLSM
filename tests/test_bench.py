"""The benchmark harness and demo must keep working; run them on tiny inputs."""
from __future__ import annotations

import importlib.util
from pathlib import Path

from atlas.options import Options

ROOT = Path(__file__).resolve().parent.parent


def load(rel: str):
    spec = importlib.util.spec_from_file_location(rel.replace("/", "_"), ROOT / rel)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_bench_harness_runs_and_reports():
    bench = load("bench/bench.py")
    opts = Options(sync_every_write=False, memtable_bytes=8 * 1024, level_base_bytes=32 * 1024,
                   target_file_bytes=8 * 1024)
    result = bench.run("smoke", opts, 2000, seed=1)
    assert result["n"] == 2000 and result["write_amp"] > 0
    assert result["miss_blocks"] < 0.5  # Bloom filters skip absent keys
    assert "| smoke | 2000 |" in bench.report([result], 1)
