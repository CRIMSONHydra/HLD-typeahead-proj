"""Application service layer: owns the singleton Store + Trie and the suggestion
logic. Later milestones extend this object with the distributed cache (M4),
trending ranker (M5), and batch writer (M6) without changing the API layer.
"""
from __future__ import annotations

import hashlib
import random
import threading
import time
from typing import Dict, List, Tuple

from . import config, metrics, ranking
from .batch import BatchWriter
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
        self.batch = BatchWriter(
            flush_fn=self.store.apply_increments,
            on_applied=self._apply_count_updates,
        )
        self._lock = threading.Lock()
        self._loaded = False
        # Single-flight lock stripes: serialise concurrent misses for the SAME
        # key so a hot prefix is recomputed once, not by every waiting request
        # (cache-stampede / thundering-herd protection).
        self._stripes = [threading.Lock() for _ in range(config.SUGGEST_LOCK_STRIPES)]
        # Count at which each query's cached prefixes were last invalidated, used
        # to apply the "refresh only on significant difference" threshold.
        self._refreshed_count: Dict[str, int] = {}

    def _stripe_for(self, key: str) -> threading.Lock:
        h = int(hashlib.md5(key.encode("utf-8")).hexdigest(), 16)
        return self._stripes[h % len(self._stripes)]

    def start(self) -> None:
        """Start background workers (called from the app lifespan)."""
        self.batch.start()

    def stop(self) -> None:
        """Flush pending writes and stop background workers (graceful shutdown)."""
        self.batch.stop()

    def _apply_count_updates(self, results) -> None:
        """Side effects after a batch is persisted: refresh the Trie and, when the
        change is significant enough, drop stale cached suggestions for the
        query's prefixes.

        Following the course guidance ("update the cache only when there's a
        significant difference"), we skip invalidation while a count change is too
        small to alter ranking — except for brand-new queries, which always
        invalidate so they surface in suggestions immediately."""
        for query, new_count in results:
            prev = self.trie.get_count(query)  # count before this batch applied
            self.trie.set_count(query, new_count)
            if self._should_refresh(query, prev, new_count):
                self.cache.invalidate_query(query)
                self._refreshed_count[query] = new_count

    def _should_refresh(self, query: str, prev_count: int, new_count: int) -> bool:
        if prev_count == 0:
            return True  # new query — must appear in suggestions right away
        base = self._refreshed_count.get(query, prev_count)
        grew = new_count - base
        return grew >= max(config.CACHE_REFRESH_ABS, config.CACHE_REFRESH_REL * base)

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
        if len(prefix) < config.MIN_PREFIX_CHARS:
            return [], "trie"  # too short — no suggestions (load reduction)
        if mode not in ranking.MODES:
            mode = "count"
        key = f"{mode}:{prefix}"
        cached = self.cache.get(key)
        if cached is not None:
            return cached, "cache"

        # Miss: single-flight so concurrent misses for this key recompute once.
        with self._stripe_for(key):
            cached = self.cache.get(key)  # another thread may have just filled it
            if cached is not None:
                return cached, "cache"
            result = self._compute_suggestions(prefix, mode)
            self.cache.set(key, result)
            return result, "trie"

    def _compute_suggestions(self, prefix: str, mode: str) -> List[Tuple[str, int]]:
        pool = self.raw_candidates(prefix)
        if mode == "recent":
            now = time.time()
            ranked = sorted(
                pool,
                key=lambda qc: ranking.enhanced_score(qc[1], self.recency.score(qc[0], now)),
                reverse=True,
            )
            return ranked[: config.MAX_SUGGESTIONS]
        return pool[: config.MAX_SUGGESTIONS]  # pool is already count-sorted

    # -- search submission (M3, batched in M6) -----------------------------
    def submit_search(self, query: str) -> int:
        """Record a submitted search.

        The count increment is buffered by the batch writer and aggregated with
        other recent searches before a single flushed write (M6) — not written
        synchronously. Recency is recorded immediately so trending reflects the
        search right away. Returns a best-effort current count
        (persisted count + still-buffered increments for this query).
        """
        query = normalize(query)
        if not query:
            return 0
        metrics.record_search()
        self.recency.record(query)  # feeds the recency-aware ranking (M5)

        # Optional Law-of-Large-Numbers sampling: process a fraction of events,
        # scaling each sampled increment up so expected counts are preserved while
        # write volume drops. rate == 1.0 -> process every event (default).
        rate = config.SEARCH_SAMPLE_RATE
        if rate < 1.0:
            if random.random() >= rate:
                return self.trie.get_count(query) + self.batch.pending(query)
            delta = max(1, round(1.0 / rate))
        else:
            delta = 1

        pending = self.batch.enqueue(query, delta)  # buffered + aggregated write
        return self.trie.get_count(query) + pending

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
