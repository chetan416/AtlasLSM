from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Options:
    # Durability: sync the WAL before acknowledging each write. With False, writes
    # survive a process crash but not power loss (ADR 0005, F1 vs F2).
    sync_every_write: bool = True

    # Memtable is flushed to an L0 segment once it holds about this many bytes.
    memtable_bytes: int = 4 * 1024 * 1024

    # Segments
    block_bytes: int = 4 * 1024          # target size of one data block
    target_file_bytes: int = 2 * 1024 * 1024  # compaction splits output at this size
    bloom_bits_per_key: int = 10         # 0 disables Bloom filters

    # Leveled compaction
    l0_compaction_trigger: int = 4       # compact L0 into L1 at this many L0 files
    level_base_bytes: int = 10 * 1024 * 1024  # size limit of L1
    level_size_ratio: int = 10           # each level is this much larger than the one above
    max_levels: int = 7
    compaction: bool = True              # False: never compact (for tests and benchmarks)

    def __post_init__(self) -> None:
        if self.memtable_bytes <= 0 or self.block_bytes <= 0 or self.target_file_bytes <= 0:
            raise ValueError("sizes must be positive")
        if self.bloom_bits_per_key < 0:
            raise ValueError("bloom_bits_per_key must be >= 0")
        if self.l0_compaction_trigger < 1 or self.level_size_ratio < 2 or self.max_levels < 2:
            raise ValueError("invalid compaction parameters")
