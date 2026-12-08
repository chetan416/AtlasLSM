from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator
from typing import Self


MAX_KEY_SIZE = 64 * 1024
MAX_VALUE_SIZE = 1024 * 1024

class StoreClosedError(RuntimeError):
    """Raised when an operation is attempted on a closed store."""

def validate_key(key: object) -> bytes:
    if type(key) is not bytes:
        raise TypeError(f"key must be bytes, got {type(key).__name__}")
    if not 0 < len(key) <= MAX_KEY_SIZE:
        raise ValueError(f"key length must be in 1..{MAX_KEY_SIZE}, got {len(key)}")
    return key

def validate_value(value: object) -> bytes:
    if type(value) is not bytes:
        raise TypeError(f"value must be bytes, got {type(value).__name__}")
    if len(value) > MAX_VALUE_SIZE:
        raise ValueError(f"value length must be <= {MAX_VALUE_SIZE}, got {len(value)}")
    return value

class KVStore(ABC):
    """Ordered key-value store contract. All implementations must pass tests/test_contract.py."""

    @abstractmethod
    def put(self, key: bytes, value: bytes) -> None: ...

    @abstractmethod
    def get(self, key: bytes) -> bytes | None: ...

    @abstractmethod
    def delete(self, key: bytes) -> None: ...

    @abstractmethod
    def scan(
        self, start: bytes | None = None, end: bytes | None = None
    ) -> Iterator[tuple[bytes, bytes]]: ...

    @abstractmethod
    def close(self) -> None: ...

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

class CorruptionError(Exception):
    """On-disk data failed validation"""