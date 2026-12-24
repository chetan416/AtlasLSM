"""Atlas benchmark harness.

Each configuration changes one policy from the baseline, so differences can be
attributed to that policy. Runs on the real filesystem in a temporary directory.

    python bench/bench.py                 # default sizes, prints a Markdown report
    python bench/bench.py --n 20000 --out docs/benchmarks.md
"""
from __future__ import annotations

import argparse
import platform
import random
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import replace

from atlas import AtlasDB, Options

# Sizes are scaled down so 100k keys (about 12 MB) spread over several levels.
BASELINE = Options(
    sync_every_write=False,
    memtable_bytes=256 * 1024,
    target_file_bytes=256 * 1024,
    level_base_bytes=1024 * 1024,
)
CONFIGS = {
    "baseline": BASELINE,
    "no bloom filter": replace(BASELINE, bloom_bits_per_key=0),
    "level ratio 4": replace(BASELINE, level_size_ratio=4),
    "no compaction": replace(BASELINE, compaction=False),
    "sync every write": replace(BASELINE, sync_every_write=True),
}
VALUE = 100


def key(i: int) -> bytes:
    """Stored keys use even i; odd i are absent keys that fall *between* stored keys,
    so key-range checks cannot skip files and only the Bloom filter can."""
    return b"key%012d" % i


def timed(fn, items) -> list[float]:
    out = []
    for item in items:
        t = time.perf_counter()
        fn(item)
        out.append(time.perf_counter() - t)
    return out


def summarize(lat: list[float]) -> dict:
    lat = sorted(lat)
    return {
        "ops_per_s": len(lat) / sum(lat) if lat else 0.0,
        "p50_us": lat[len(lat) // 2] * 1e6,
        "p99_us": lat[int(len(lat) * 0.99)] * 1e6,
    }


def run(name: str, opts: Options, n: int, seed: int) -> dict:
    d = tempfile.mkdtemp(prefix="atlas-bench-")
    try:
        rng = random.Random(seed)
        db = AtlasDB(d, opts)
        order = [2 * i for i in range(n)]
        rng.shuffle(order)
        writes = timed(lambda i: db.put(key(i), bytes([i % 256]) * VALUE), order)
        write_stats = db.stats()
        probes = [2 * rng.randrange(n) for _ in range(min(n, 5000))]
        db.metrics.clear()
        hits = timed(lambda i: db.get(key(i)), probes)
        hit_files = db.metrics["files_consulted"] / len(probes)
        hit_blocks = db.metrics["blocks_read"] / len(probes)
        db.metrics.clear()
        misses = timed(lambda i: db.get(key(i + 1)), probes)  # odd: absent, inside the key range
        miss_files = db.metrics["files_consulted"] / len(probes)
        miss_blocks = db.metrics["blocks_read"] / len(probes)
        t = time.perf_counter()
        scanned = sum(1 for _ in db.scan())
        scan_s = time.perf_counter() - t
        assert scanned == n
        result = {
            "config": name,
            "n": n,
            "write": summarize(writes),
            "get_hit": summarize(hits),
            "get_miss": summarize(misses),
            "hit_files": hit_files,
            "hit_blocks": hit_blocks,
            "miss_files": miss_files,
            "miss_blocks": miss_blocks,
            "scan_keys_per_s": n / scan_s,
            "files_per_level": [c for c in write_stats["files_per_level"]],
            "write_amp": write_stats["write_amplification"],
            "space_amp": db.space_amplification(),
        }
        db.close()
        return result
    finally:
        shutil.rmtree(d, ignore_errors=True)


def environment() -> list[str]:
    cpu = platform.processor() or platform.machine()
    if sys.platform == "darwin":
        try:
            cpu = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"],
                                 capture_output=True, text=True).stdout.strip() or cpu
        except OSError:
            pass
    return [
        f"- OS: {platform.system()} {platform.release()} ({platform.machine()})",
        f"- CPU: {cpu}",
        f"- Python: {platform.python_implementation()} {platform.python_version()}",
        f"- Temp directory: {tempfile.gettempdir()}",
    ]


def report(results: list[dict], seed: int) -> str:
    lines = ["## Environment", "", *environment(), f"- Seed: {seed}", "", "## Results", ""]
    lines += [
        "| config | n | write ops/s | write p99 us | get hit ops/s | get miss ops/s "
        "| files/get hit | blocks/get hit | files/get miss | blocks/get miss | scan keys/s "
        "| files per level | write amp | space amp |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|",
    ]
    for r in results:
        lines.append(
            f"| {r['config']} | {r['n']} | {r['write']['ops_per_s']:,.0f} | {r['write']['p99_us']:,.0f} "
            f"| {r['get_hit']['ops_per_s']:,.0f} | {r['get_miss']['ops_per_s']:,.0f} "
            f"| {r['hit_files']:.2f} | {r['hit_blocks']:.2f} | {r['miss_files']:.2f} | {r['miss_blocks']:.2f} "
            f"| {r['scan_keys_per_s']:,.0f} | {r['files_per_level']} "
            f"| {r['write_amp']:.2f} | {r['space_amp']:.2f} |"
        )
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=100_000, help="keys per configuration")
    ap.add_argument("--sync-n", type=int, default=3_000, help="keys for the sync-every-write run")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--out", help="also write the report to this file")
    args = ap.parse_args()
    results = []
    for name, opts in CONFIGS.items():
        n = args.sync_n if opts.sync_every_write else args.n
        print(f"running {name} (n={n})...", file=sys.stderr)
        results.append(run(name, opts, n, args.seed))
    text = report(results, args.seed)
    print(text)
    if args.out:
        with open(args.out, "w") as f:  # bench/ is outside the package: no storage seam rule
            f.write(text)


if __name__ == "__main__":
    main()
