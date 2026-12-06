# ADR-0001: Record API Contract for Phase 1

## Status
Accepted

## Context
We are building a KVStore. Before implementing the complex LSM Tree, we need a simple reference implementation (Oracle) to test against. We need to define strict rules for `put`, `get`, `delete`, and `scan` to ensure consistency across all future implementations.

## Decision
1. Keys and Values are `bytes`, which are immutable. `str` and `bytearray` are rejected.
2. Keys must be non-empty and at most 64 KiB. Values may be empty and at most 1 MiB.
3. `b""` as a value is different from "missing", which is None.
4. `delete` on a missing key is no-op, not an error. That makes it idempotent, which matters for WAL replay later.
5. `scan(start, end)` is half open `start <= key < end`. `None` means unbounded. Results come in ascending byte order
6. Every operation on a closed store raises `StoreClosedError`. Calling `close()` twice is allowed.

## Consequences
*   **Pros**: 
    *   Clear definition of behavior for edge cases (e.g., empty values, missing keys).
    *   Easy to write tests because the Oracle is obviously correct.
    *   Prevents ambiguity when developers implement the LSM Tree later.
*   **Cons**: 
    *   Adds a small overhead to test suite (must run against two implementations).
    *   Requires discipline to keep the ADR updated if contract changes.