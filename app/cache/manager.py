"""DistributedCache: routes suggestion lookups to the right cache node using a
consistent-hashing ring, and records global hit/miss metrics.

The cache key is the normalized prefix. Values are the precomputed suggestion
lists. On a count change, the owning nodes for the affected prefixes are told to
invalidate those keys (see invalidate_query).
"""
from __future__ import annotations

from typing import Any, List, Optional

from .. import config, metrics
from .node import CacheNode
from .ring import ConsistentHashRing


class DistributedCache:
    def __init__(
        self,
        n_nodes: int = config.CACHE_NODES,
        vnodes: int = config.CACHE_VNODES,
        capacity: int = config.CACHE_CAPACITY,
        ttl: float = config.CACHE_TTL_SECONDS,
    ) -> None:
        self.node_ids = [f"cache-{i}" for i in range(n_nodes)]
        self.nodes = {
            nid: CacheNode(nid, capacity=capacity, ttl=ttl) for nid in self.node_ids
        }
        self.ring = ConsistentHashRing(self.node_ids, vnodes=vnodes)

    def node_for(self, key: str) -> CacheNode:
        return self.nodes[self.ring.get_node(key)]

    def get(self, key: str) -> Optional[Any]:
        """Return cached value or None, recording a global hit/miss."""
        value = self.node_for(key).get(key)
        metrics.record_cache(hit=value is not None)
        return value

    def set(self, key: str, value: Any) -> None:
        self.node_for(key).set(key, value)

    def invalidate(self, key: str) -> bool:
        return self.node_for(key).delete(key)

    def invalidate_query(self, query: str, modes=("count", "recent")) -> List[str]:
        """Invalidate every cached prefix key whose suggestions could change
        because ``query``'s count/recency changed: for each ranking mode,
        query[:1], query[:2], … up to MAX_PREFIX_LEN. Returns invalidated keys."""
        invalidated = []
        upto = min(len(query), config.MAX_PREFIX_LEN)
        for mode in modes:
            for i in range(1, upto + 1):
                key = f"{mode}:{query[:i]}"
                if self.invalidate(key):
                    invalidated.append(key)
        return invalidated

    # -- introspection (for /cache/debug and /metrics) ---------------------
    def debug(self, key: str) -> dict:
        """Which node owns ``key`` and whether it is currently a live hit.
        Non-mutating: does not affect LRU order or hit/miss counters."""
        node = self.node_for(key)
        return {"node": node.node_id, "hit": node.peek(key)}

    def stats(self) -> dict:
        return {
            "nodes": [self.nodes[nid].stats() for nid in self.node_ids],
            "ring_distribution": self.ring.distribution(),
            "vnodes_per_node": self.ring.vnodes,
        }
