"""In-memory table of recent writes, holding every version of every key."""
from __future__ import annotations

from bisect import bisect_left, bisect_right, insort
from collections.abc import Iterator

from atlas.codec import WalEntry

# Rough per-version overhead, so many tiny writes still trigger a flush.
_ENTRY_OVERHEAD = 32


class Memtable:
    """Versions are kept per key; iteration order is (key ascending, seqno descending).

    Writes only ever add versions, so readers filter by seqno instead of copying data.
    """

    def __init__(self) -> None:
        self._keys: list[bytes] = []  # sorted, unique
        self._versions: dict[bytes, list[WalEntry]] = {}  # per key, seqno ascending
        self.approximate_bytes = 0
        self.count = 0

    def add(self, entry: WalEntry) -> None:
        versions = self._versions.get(entry.key)
        if versions is None:
            insort(self._keys, entry.key)
            self._versions[entry.key] = [entry]
        else:
            if entry.seqno <= versions[-1].seqno:
                raise ValueError("versions must be added in increasing seqno order")
            versions.append(entry)
        self.approximate_bytes += len(entry.key) + len(entry.value) + _ENTRY_OVERHEAD
        self.count += 1

    def get(self, key: bytes, snapshot: int) -> WalEntry | None:
        """Newest version of `key` with seqno <= snapshot, or None if there is none."""
        for entry in reversed(self._versions.get(key, ())):
            if entry.seqno <= snapshot:
                return entry
        return None

    def entries(self, start: bytes | None = None) -> Iterator[WalEntry]:
        """All versions from `start` on, in (key asc, seqno desc) order.

        Safe while the memtable keeps changing: the position is found again by key on
        every step, and versions added later carry higher seqnos that readers ignore.
        """
        i = 0 if start is None else bisect_left(self._keys, start)
        while i < len(self._keys):
            key = self._keys[i]
            yield from reversed(list(self._versions[key]))
            i = bisect_right(self._keys, key)

    def __len__(self) -> int:
        return self.count
