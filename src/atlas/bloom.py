"""Bloom filter: "is this key possibly in the set?" No false negatives.

Sizing (Bloom 1970): with m bits, n keys and k hash functions, the false-positive rate is
about (1 - e^(-k n / m))^k, which is smallest at k = (m / n) ln 2. At 10 bits per key
that gives k = 7 and roughly a 0.8% false-positive rate.

Encoding: k (u8) followed by the bit array. The k positions come from one 64-bit hash
split into two halves (Kirsch-Mitzenmacher double hashing): pos_i = h1 + i * h2 mod m.
"""
from __future__ import annotations

import hashlib
import math
from collections.abc import Iterable


def _hashes(key: bytes) -> tuple[int, int]:
    h = int.from_bytes(hashlib.blake2b(key, digest_size=8).digest(), "little")
    return h & 0xFFFFFFFF, (h >> 32) | 1  # odd step, so positions cycle through all bits


def optimal_k(bits_per_key: int) -> int:
    return max(1, min(30, round(bits_per_key * math.log(2))))


def build(keys: Iterable[bytes], bits_per_key: int) -> bytes:
    key_list = list(keys)
    nbits = max(64, len(key_list) * bits_per_key)
    nbits = (nbits + 7) // 8 * 8
    k = optimal_k(bits_per_key)
    bits = bytearray(nbits // 8)
    for key in key_list:
        h1, h2 = _hashes(key)
        for i in range(k):
            pos = (h1 + i * h2) % nbits
            bits[pos >> 3] |= 1 << (pos & 7)
    return bytes([k]) + bytes(bits)


def may_contain(bloom: bytes, key: bytes) -> bool:
    if len(bloom) < 2:
        return True  # no filter: everything is possible
    k, bits = bloom[0], bloom[1:]
    nbits = len(bits) * 8
    h1, h2 = _hashes(key)
    for i in range(k):
        pos = (h1 + i * h2) % nbits
        if not bits[pos >> 3] & (1 << (pos & 7)):
            return False
    return True


def expected_fp_rate(bits_per_key: int) -> float:
    k = optimal_k(bits_per_key)
    return (1 - math.exp(-k / bits_per_key)) ** k
