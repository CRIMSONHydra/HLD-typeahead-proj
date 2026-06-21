"""Consistent-hashing ring.

Each physical node is placed at ``vnodes`` positions on a 0..2^128 ring (virtual
nodes) so keys distribute evenly and adding/removing a node only remaps a small
fraction of keys. A key is owned by the first node clockwise from its hash.
"""
from __future__ import annotations

import bisect
import hashlib
from typing import List, Tuple


def _hash(value: str) -> int:
    return int(hashlib.md5(value.encode("utf-8")).hexdigest(), 16)


class ConsistentHashRing:
    def __init__(self, node_ids: List[str], vnodes: int = 150) -> None:
        self.vnodes = vnodes
        self._ring: List[Tuple[int, str]] = []  # sorted (position, node_id)
        self._nodes: set[str] = set()
        for node_id in node_ids:
            self.add_node(node_id)

    def add_node(self, node_id: str) -> None:
        if node_id in self._nodes:
            return
        self._nodes.add(node_id)
        for i in range(self.vnodes):
            pos = _hash(f"{node_id}#{i}")
            bisect.insort(self._ring, (pos, node_id))

    def remove_node(self, node_id: str) -> None:
        if node_id not in self._nodes:
            return
        self._nodes.discard(node_id)
        self._ring = [(p, n) for (p, n) in self._ring if n != node_id]

    def get_node(self, key: str) -> str:
        """Return the node id that owns ``key`` (first node clockwise)."""
        if not self._ring:
            raise RuntimeError("consistent hash ring is empty")
        pos = _hash(key)
        idx = bisect.bisect(self._ring, (pos, chr(0x10FFFF)))
        if idx == len(self._ring):
            idx = 0  # wrap around the ring
        return self._ring[idx][1]

    def distribution(self) -> dict:
        """vnode count per node — useful to show even key spreading."""
        counts: dict[str, int] = {n: 0 for n in self._nodes}
        for _, node_id in self._ring:
            counts[node_id] += 1
        return counts
