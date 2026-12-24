"""Deterministic random workloads, shared by tests and the crash worker.

Operation i of workload `seed` is always the same, so a parent process can recompute
exactly what a killed child was doing.
"""
from __future__ import annotations

import random
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Op:
    kind: str  # "put" or "delete"
    key: bytes
    value: bytes = b""


def op_at(seed: int, i: int, *, keyspace: int = 200, max_value: int = 120) -> Op:
    rng = random.Random(seed * 1_000_003 + i)
    key = b"k%04d" % rng.randrange(keyspace)  # small key space: overwrites and deletes collide
    if rng.random() < 0.3:
        return Op("delete", key)
    return Op("put", key, bytes([rng.randrange(256)]) * rng.randrange(max_value))


def apply(model: dict[bytes, bytes], op: Op) -> None:
    if op.kind == "put":
        model[op.key] = op.value
    else:
        model.pop(op.key, None)


def run(store, op: Op) -> None:
    if op.kind == "put":
        store.put(op.key, op.value)
    else:
        store.delete(op.key)


def model_after(seed: int, n: int, **kw) -> dict[bytes, bytes]:
    model: dict[bytes, bytes] = {}
    for i in range(n):
        apply(model, op_at(seed, i, **kw))
    return model
