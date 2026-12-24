"""Leveled compaction.

Picking (highest score >= 1 wins):
- L0: score = number of L0 files / l0_compaction_trigger. Compacts *all* L0 files plus
  the overlapping L1 files, so every version in L0 is newer than any in L1+.
- Ln (n >= 1): score = bytes in Ln / (level_base_bytes * level_size_ratio^(n-1)).
  Compacts one Ln file (round-robin by key) plus the overlapping Ln+1 files.
The last level is never compacted further.

Merging keeps, for each key, the newest version visible to each live snapshot (and to
"now"); everything else is shadowed and dropped.

Tombstone rule: after that, a tombstone that is the *oldest* version kept for its key is
dropped when no level deeper than the output level can contain the key. Nothing older
then exists anywhere, so every reader (current or snapshot) still sees "absent". If an
older version is kept for a snapshot, the tombstone above it must stay, or that older
version would resurrect for current readers.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import groupby

from atlas.codec import Kind, WalEntry
from atlas.options import Options
from atlas.segment import SegmentReader


@dataclass(frozen=True)
class Compaction:
    level: int                          # inputs come from here; outputs go to level + 1
    inputs: tuple[SegmentReader, ...]   # from `level`
    overlapping: tuple[SegmentReader, ...]  # from `level + 1`

    @property
    def output_level(self) -> int:
        return self.level + 1

    def all_inputs(self) -> tuple[SegmentReader, ...]:
        return self.inputs + self.overlapping


def level_limit(options: Options, level: int) -> int:
    return options.level_base_bytes * options.level_size_ratio ** (level - 1)


def key_range(files: Sequence[SegmentReader]) -> tuple[bytes, bytes]:
    return min(f.meta.smallest for f in files), max(f.meta.largest for f in files)


def overlapping(level: Sequence[SegmentReader], smallest: bytes, largest: bytes) -> tuple[SegmentReader, ...]:
    return tuple(f for f in level if f.meta.overlaps(smallest, largest))


def pick(
    levels: Sequence[Sequence[SegmentReader]], options: Options, pointers: dict[int, bytes]
) -> Compaction | None:
    best: tuple[float, int] | None = None
    if levels[0]:
        best = (len(levels[0]) / options.l0_compaction_trigger, 0)
    for n in range(1, len(levels) - 1):
        size = sum(f.size for f in levels[n])
        score = size / level_limit(options, n)
        if best is None or score > best[0]:
            best = (score, n)
    if best is None or best[0] < 1:
        return None
    _, n = best
    if n == 0:
        inputs = tuple(levels[0])
    else:
        # Round-robin: the first file starting after where this level last compacted.
        files = levels[n]
        after = pointers.get(n)
        i = 0 if after is None else bisect_right([f.meta.smallest for f in files], after)
        inputs = (files[i % len(files)],)
    smallest, largest = key_range(inputs)
    return Compaction(n, inputs, overlapping(levels[n + 1], smallest, largest))


def may_exist_below(levels: Sequence[Sequence[SegmentReader]], output_level: int, key: bytes) -> bool:
    """Could a level deeper than `output_level` hold a version of `key`? (Conservative.)"""
    for level in levels[output_level + 1 :]:
        i = bisect_left([f.meta.largest for f in level], key)
        if i < len(level) and level[i].meta.smallest <= key:
            return True
    return False


def compacted_versions(
    versions: list[WalEntry], snapshots: Sequence[int], *, drop_tombstones: bool
) -> list[WalEntry]:
    """Versions of one key (seqno descending) that must survive compaction."""
    kept: list[WalEntry] = []
    last_bucket = None
    for v in versions:
        # The oldest reader that sees v as newest: the smallest snapshot >= v.seqno,
        # or "now" (len(snapshots)) if no snapshot is that new.
        bucket = bisect_left(snapshots, v.seqno)
        if bucket != last_bucket:
            kept.append(v)
            last_bucket = bucket
    if drop_tombstones:
        while kept and kept[-1].kind is Kind.DELETE:
            kept.pop()
    return kept


def merged_output(
    compaction: Compaction,
    levels: Sequence[Sequence[SegmentReader]],
    snapshots: Sequence[int],
    merge,
) -> Iterator[list[WalEntry]]:
    """Yield, per key, the versions to write to the output level."""
    sources = [f.entries() for f in compaction.all_inputs()]
    for key, group in groupby(merge(sources), key=lambda e: e.key):
        kept = compacted_versions(
            list(group),
            snapshots,
            drop_tombstones=not may_exist_below(levels, compaction.output_level, key),
        )
        if kept:
            yield kept
