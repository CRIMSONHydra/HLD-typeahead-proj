"""In-memory prefix Trie for typeahead suggestions.

Each terminal node stores the query's search ``count``. A prefix lookup walks to
the prefix node in O(len(prefix)) and then returns a *candidate pool*: the top-N
descendant queries by count. The pool is memoised on the node and invalidated for
the affected prefixes whenever a count changes, so repeated lookups are cheap.

The pool is intentionally larger than the number of suggestions shown so that a
recency-aware ranker (M5) can re-score it without missing strong candidates.
"""
from __future__ import annotations

import heapq
import threading
from typing import Dict, List, Optional, Tuple

from . import config


class _Node:
    __slots__ = ("children", "count", "is_word", "pool")

    def __init__(self) -> None:
        self.children: Dict[str, "_Node"] = {}
        self.count: int = 0
        self.is_word: bool = False
        # Memoised top-by-count candidate pool for this subtree, or None.
        self.pool: Optional[List[Tuple[str, int]]] = None


class Trie:
    """Thread-safe prefix trie with memoised candidate pools."""

    def __init__(self, pool_size: int = config.CANDIDATE_POOL) -> None:
        self._root = _Node()
        self._pool_size = pool_size
        self._lock = threading.RLock()
        self.size = 0  # distinct queries

    # -- build / mutate -----------------------------------------------------
    def insert(self, query: str, count: int) -> None:
        """Insert or overwrite a query's count (used during bulk load)."""
        with self._lock:
            node = self._root
            for ch in query:
                nxt = node.children.get(ch)
                if nxt is None:
                    nxt = _Node()
                    node.children[ch] = nxt
                node = nxt
            if not node.is_word:
                node.is_word = True
                self.size += 1
            node.count = count

    def bulk_load(self, rows) -> None:
        for query, count in rows:
            self.insert(query, count)

    def set_count(self, query: str, count: int) -> None:
        """Set a query's count, inserting it if new, and invalidate pools along
        the path so stale memoised suggestions are recomputed lazily."""
        with self._lock:
            path = [self._root]
            node = self._root
            for ch in query:
                nxt = node.children.get(ch)
                if nxt is None:
                    nxt = _Node()
                    node.children[ch] = nxt
                node = nxt
                path.append(node)
            if not node.is_word:
                node.is_word = True
                self.size += 1
            node.count = count
            # Every node on the path is an ancestor whose pool may now be stale.
            for n in path:
                n.pool = None

    def get_count(self, query: str) -> int:
        node = self._find(query)
        return node.count if node and node.is_word else 0

    # -- query --------------------------------------------------------------
    def _find(self, prefix: str) -> Optional[_Node]:
        node = self._root
        for ch in prefix:
            node = node.children.get(ch)
            if node is None:
                return None
        return node

    def candidates(self, prefix: str) -> List[Tuple[str, int]]:
        """Return the memoised top-by-count candidate pool for ``prefix``.

        Returns ``(query, count)`` tuples sorted by count descending. Empty list
        if the prefix matches nothing.
        """
        with self._lock:
            node = self._find(prefix)
            if node is None:
                return []
            if node.pool is None:
                node.pool = self._build_pool(node, prefix)
            return list(node.pool)

    def _build_pool(self, node: _Node, prefix: str) -> List[Tuple[str, int]]:
        # DFS the subtree collecting all complete queries, keep top-N by count.
        collected: List[Tuple[int, str]] = []  # (count, query)
        stack = [(node, prefix)]
        while stack:
            cur, word = stack.pop()
            if cur.is_word:
                collected.append((cur.count, word))
            for ch, child in cur.children.items():
                stack.append((child, word + ch))
        top = heapq.nlargest(self._pool_size, collected)
        return [(word, count) for count, word in top]
