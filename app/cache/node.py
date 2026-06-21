"""A single cache node: an LRU store with per-entry TTL.

Each node is independent and knows nothing about the others — in production each
would be a separate Redis/Memcached instance. The DistributedCache decides which
node owns a given key via consistent hashing.
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from typing import Any, Optional


class CacheNode:
    def __init__(self, node_id: str, capacity: int, ttl: float) -> None:
        self.node_id = node_id
        self.capacity = capacity
        self.ttl = ttl
        self._store: "OrderedDict[str, tuple[Any, float]]" = OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0
        self.evictions = 0
        self.expirations = 0

    def get(self, key: str) -> Optional[Any]:
        now = time.time()
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                self.misses += 1
                return None
            value, expiry = entry
            if expiry < now:
                # Lazily evict expired entries.
                del self._store[key]
                self.expirations += 1
                self.misses += 1
                return None
            self._store.move_to_end(key)  # mark as most-recently used
            self.hits += 1
            return value

    def set(self, key: str, value: Any) -> None:
        with self._lock:
            if key in self._store:
                self._store.move_to_end(key)
            self._store[key] = (value, time.time() + self.ttl)
            while len(self._store) > self.capacity:
                self._store.popitem(last=False)  # evict least-recently used
                self.evictions += 1

    def delete(self, key: str) -> bool:
        with self._lock:
            return self._store.pop(key, None) is not None

    def peek(self, key: str) -> bool:
        """Return True if a live (non-expired) entry exists, without touching
        LRU order or hit/miss counters. Used by /cache/debug."""
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                return False
            return entry[1] >= time.time()

    def clear(self) -> None:
        with self._lock:
            self._store.clear()

    def stats(self) -> dict:
        with self._lock:
            total = self.hits + self.misses
            return {
                "node": self.node_id,
                "size": len(self._store),
                "capacity": self.capacity,
                "hits": self.hits,
                "misses": self.misses,
                "hit_rate": round(self.hits / total, 4) if total else 0.0,
                "evictions": self.evictions,
                "expirations": self.expirations,
            }
