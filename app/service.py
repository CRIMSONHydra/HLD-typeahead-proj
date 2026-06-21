"""Application service layer: owns the singleton Store + Trie and the suggestion
logic. Later milestones extend this object with the distributed cache (M4),
trending ranker (M5), and batch writer (M6) without changing the API layer.
"""
from __future__ import annotations

import threading
from typing import List, Tuple

from . import config
from .store import Store
from .trie import Trie


def normalize(text: str) -> str:
    """Normalize a prefix/query: trim + lowercase (mixed-case input handling)."""
    return (text or "").strip().lower()


class TypeaheadService:
    def __init__(self) -> None:
        self.store = Store()
        self.trie = Trie()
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

    def suggest(self, prefix: str) -> List[Tuple[str, int]]:
        """Basic suggestions: prefix matches sorted by count desc, capped.

        Empty/whitespace input -> []. No matches -> []. (M5 adds recency mode.)
        """
        prefix = normalize(prefix)
        if not prefix:
            return []
        return self.raw_candidates(prefix)[: config.MAX_SUGGESTIONS]
