# ADR 0001: Public API contract and non-goals

- **Status:** Accepted
- **Date:** 2026-11-21
- **Deciders:** Project owner

## Context

Atlas is an embedded, ordered key-value store built on an LSM tree. Before writing any
storage code, the observable behaviour of the store must be frozen so that:

1. every implementation (the in-memory reference oracle now, the LSM engine later) can be
   checked against one shared contract test suite, and
2. edge cases (empty values, deleting missing keys, scan bounds, use after close) have one
   defined answer instead of whatever the implementation happens to do.

## Decision

### Interface

All stores implement the abstract class `atlas.api.KVStore`:

<table>
  <thead>
    <tr>
      <th>Operation</th>
      <th>Signature</th>
      <th>Behaviour</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td>put</td>
      <td><code>put(key: bytes, value: bytes) -&gt; None</code></td>
      <td>Inserts or overwrites. Last write wins.</td>
    </tr>
    <tr>
      <td>get</td>
      <td><code>get(key: bytes) -&gt; bytes | None</code></td>
      <td>Returns the current value, or <code>None</code> if absent or deleted.</td>
    </tr>
    <tr>
      <td>delete</td>
      <td><code>delete(key: bytes) -&gt; None</code></td>
      <td>Removes the key. Deleting a missing key is a no-op, not an error.</td>
    </tr>
    <tr>
      <td>scan</td>
      <td><code>scan(start: bytes | None = None, end: bytes | None = None) -&gt; Iterator[tuple[bytes, bytes]]</code></td>
      <td>Yields live pairs with <code>start &lt;= key &lt; end</code> in ascending byte order. <code>None</code> means unbounded.</td>
    </tr>
    <tr>
      <td>close</td>
      <td><code>close() -&gt; None</code></td>
      <td>Releases resources. Calling it more than once is allowed.</td>
    </tr>
  </tbody>
</table>

Stores also support the context-manager protocol (`with store: ...`), which calls `close()`
on exit.

### Data rules

- Keys and values must be exactly of type `bytes`. `str`, `bytearray`, `memoryview` and
  subclasses of `bytes` are rejected with `TypeError`.
- Key length must be between 1 and 64 KiB (`MAX_KEY_SIZE`). Empty keys are rejected.
- Value length must be between 0 and 1 MiB (`MAX_VALUE_SIZE`). An empty value `b""` is
  a real value and is distinct from "absent" (`None`).
- Keys are ordered by plain byte-wise comparison (Python `bytes` ordering).
- Size violations raise `ValueError`.

### Scan semantics

- The range is half-open: `start` is included, `end` is excluded.
- If `start >= end`, the scan is empty.
- A scan is **point-in-time**: the result reflects the store at the moment `scan()` was
  called. Writes made afterwards, while the caller is still iterating, are not visible.
- Errors such as `StoreClosedError` are raised when `scan()` is called, not lazily on the
  first iteration.

### Lifecycle

- Every operation on a closed store raises `StoreClosedError`.

### Testing

- `atlas.reference.ReferenceStore` is a deliberately naive, dictionary-based oracle. It
  is never optimized; its only purpose is to be obviously correct.
- `tests/test_contract.py` defines the contract. Every implementation is added to its
  `FACTORIES` list and must pass every test, including the randomized property test.

## Consequences

- Rejecting mutable `bytearray` means the store can keep references to callers' keys and
  values without copying them, because those objects cannot change after `put` returns.
- Idempotent `delete` makes WAL replay safe: replaying a delete for a key that is already
  gone is harmless.
- Point-in-time scans become a requirement on the LSM engine. They will be implemented
  with sequence numbers rather than by copying data.
- Disallowing empty keys means `None` is the only way to express an unbounded scan
  start, which keeps the bound semantics unambiguous.
- Any future change to these rules requires a new ADR that supersedes this one.

## Non-goals

These are explicitly out of scope:

- **Multi-process access.** Exactly one process may open a database directory at a time.
- **Transactions / ACID.** There are no multi-key atomic operations, no isolation levels,
  and no rollback. Only single-operation semantics are provided.
- **Networking.** Atlas is an embedded library, not a server.
- **Custom key comparators.** Ordering is byte-wise only.
- **Non-bytes types.** Serialization of application objects is the caller's job.
- **Secondary indexes, TTL/expiry, compression, encryption.**

## Alternatives considered

- **Accept `str` keys and encode them internally.** Rejected: it hides an encoding choice
  inside the store and makes byte ordering surprising for non-ASCII text.
- **Raise `KeyError` when deleting a missing key.** Rejected: it would make WAL replay
  and retried deletes fail.
- **Lazy (generator-based) scans that see concurrent writes.** Rejected: the results
  would depend on timing and be impossible to test deterministically.