from __future__ import annotations

from collections.abc import Iterator
from atlas.api import KVStore, StoreClosedError, validate_key, validate_value

class ReferenceStore(KVStore):
    """Deliberately naive in-memory oracle. Optimize for obviousness, never speed."""

    def __init__(self) -> None:
        self._data: dict[bytes, bytes] = {}
        self._closed = False

    def _check_open(self) -> None:
        if self._closed:
            raise StoreClosedError("store is closed")

    def put(self, key: bytes, value: bytes) -> None:
        self._check_open()
        self._data[validate_key(key)] = validate_value(value)

    def get(self, key: bytes) -> bytes | None:
        self._check_open()
        return self._data.get(validate_key(key))

    def delete(self, key: bytes) -> None:
        self._check_open()
        self._data.pop(validate_key(key), None)

    def scan(self, start: bytes | None = None, end: bytes | None = None) -> Iterator[tuple[bytes, bytes]]:
        self._check_open()
        if start is not None:
            validate_key(start)
        if end is not None:
            validate_key(end)
        items = sorted(
            (k, v)
            for k, v in self._data.items()
            if (start is None or k >= start) and (end is None or k < end)
        )
        return iter(items)

    def close(self) -> None:
        self._closed = True