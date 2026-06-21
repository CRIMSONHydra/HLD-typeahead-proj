"""Application service layer: owns the singleton Store + Trie and the suggestion
logic. Later milestones extend this object with the distributed cache (M4),
trending ranker (M5), and batch writer (M6) without changing the API layer.
"""
from __future__ import annotations

import threading
import time
from typing import List, Tuple

from . import config, metrics, ranking
from .cache import DistributedCache
from .ranking import RecencyTracker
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
        self.recency = RecencyTracker()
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

    def suggest(self, prefix: str, mode: str = "count") -> Tuple[List[Tuple[str, int]], str]:
        """Cache-first suggestions in the requested ranking ``mode``.

        ``mode="count"``  -> sort matches by overall count (basic).
        ``mode="recent"`` -> re-rank the candidate pool with the recency-aware
                             score (enhanced).

        Returns ``(suggestions, source)`` where source is ``"cache"`` or
        ``"trie"``. Empty/whitespace input -> []. No matches -> []. The cache
        sits in front of the Trie, routed by consistent hashing; the cache key
        is namespaced by mode so the two rankings don't collide.
        """
        prefix = normalize(prefix)
        if not prefix:
            return [], "trie"
        if mode not in ranking.MODES:
            mode = "count"
        key = f"{mode}:{prefix}"
        cached = self.cache.get(key)
        if cached is not None:
            return cached, "cache"

        pool = self.raw_candidates(prefix)
        if mode == "recent":
            now = time.time()
            ranked = sorted(
                pool,
                key=lambda qc: ranking.enhanced_score(qc[1], self.recency.score(qc[0], now)),
                reverse=True,
            )
            result = ranked[: config.MAX_SUGGESTIONS]
        else:
            result = pool[: config.MAX_SUGGESTIONS]  # pool is already count-sorted
        self.cache.set(key, result)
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
        self.recency.record(query)  # feeds the recency-aware ranking (M5)
        results = self.store.apply_increments({query: 1})
        new_count = results[0][1] if results else 0
        self.trie.set_count(query, new_count)
        # Stale cached suggestion lists for this query's prefixes must be dropped.
        self.cache.invalidate_query(query)
        return new_count

    # -- trending (M5) ------------------------------------------------------
    def trending(self, mode: str = "count") -> List[Tuple[str, int, float]]:
        """Top trending queries as ``(query, count, score)``.

        ``mode="count"``  -> overall most-searched (basic).
        ``mode="recent"`` -> recency-aware blend of popularity + recent activity,
                             so currently-surging queries rank above stale giants.
        """
        if mode not in ranking.MODES:
            mode = "count"
        if mode == "count":
            rows = self.store.top_n(config.TRENDING_SIZE)
            return [(q, c, ranking.basic_score(c)) for q, c, _ in rows]

        # Enhanced: candidates = recently active queries + the popularity leaders.
        now = time.time()
        candidates = {q for q, _ in self.recency.active_queries(now)}
        candidates.update(q for q, _, _ in self.store.top_n(config.TRENDING_SIZE))
        scored = []
        for q in candidates:
            count = self.trie.get_count(q)
            score = ranking.enhanced_score(count, self.recency.score(q, now))
            scored.append((q, count, score))
        scored.sort(key=lambda x: x[2], reverse=True)
        return scored[: config.TRENDING_SIZE]
