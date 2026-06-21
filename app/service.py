"""Application service layer: owns the singleton Store + Trie and the suggestion
logic. Later milestones extend this object with the distributed cache (M4),
trending ranker (M5), and batch writer (M6) without changing the API layer.
"""
from __future__ import annotations

import threading
from typing import List, Tuple

from . import config, metrics
from .cache import DistributedCache
from .store import Store
from .trie import Trie


def normalize(text: str) -> str:
    """Normalize a prefix/query: trim + lowercase (mixed-case input handling)."""
    return (text or "").strip().lower()


class TypeaheadService:
    def __init__(self) -> None:
        self.store = Store()
        self.trie = Trie()
        self.cache = DistributedCache()
        self._lock = threading.Lock()
        self._loaded = False

    def load_index(self) -> int:
        """Build the in-memory Trie from the primary store. Returns row count."""
        with self._lock:
            self.trie = Trie()
            self.trie.bulk_load(self.store.load_all())
            self._loaded = True
            return self.trie.size

    @property
    def loaded(self) -> bool:
        return self._loaded

    # -- suggestions --------------------------------------------------------
    def raw_candidates(self, prefix: str) -> List[Tuple[str, int]]:
        """Top-by-count candidate pool from the Trie for a normalized prefix."""
        return self.trie.candidates(prefix)

    def suggest(self, prefix: str) -> Tuple[List[Tuple[str, int]], str]:
        """Cache-first basic suggestions.

        Returns ``(suggestions, source)`` where source is ``"cache"`` or
        ``"trie"``. Empty/whitespace input -> []. No matches -> []. The cache
        sits in front of the Trie and is routed by consistent hashing.
        (M5 adds the recency-aware ranking mode.)
        """
        prefix = normalize(prefix)
        if not prefix:
            return [], "trie"
        cached = self.cache.get(prefix)
        if cached is not None:
            return cached, "cache"
        result = self.raw_candidates(prefix)[: config.MAX_SUGGESTIONS]
        self.cache.set(prefix, result)
        return result, "trie"

    # -- search submission (M3) --------------------------------------------
    def submit_search(self, query: str) -> int:
        """Record a submitted search and update its count.

        Existing query -> count increments; new query -> inserted with an
        initial count. The Trie is refreshed so the change is reflected in
        subsequent suggestions. Returns the query's new count.

        NOTE: this writes to the primary store synchronously, one write per
        search. M6 replaces this with a buffered, aggregated batch writer to
        cut the physical write volume.
        """
        query = normalize(query)
        if not query:
            return 0
        metrics.record_search()
        results = self.store.apply_increments({query: 1})
        new_count = results[0][1] if results else 0
        self.trie.set_count(query, new_count)
        # Stale cached suggestion lists for this query's prefixes must be dropped.
        self.cache.invalidate_query(query)
        return new_count
