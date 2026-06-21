"""Ranking strategies for suggestions and trending.

Two modes the assignment asks us to contrast:

* ``count``  (basic)    — rank purely by overall historical search count.
* ``recent`` (enhanced) — blend historical popularity with a *time-decayed*
  count of recent searches.

The recency component uses exponential decay with a configurable half-life. A
burst of recent searches lifts a query, but the boost decays over time, so an
old once-popular query does NOT stay permanently over-ranked — it falls back to
its historical baseline once the recent activity ages out.

Enhanced score:  log10(1 + count)  +  RECENCY_BOOST * decayed_recent_hits

log10 keeps the huge dataset counts (up to ~1e8) on a comparable scale to the
small recent-hit counts so the recency boost is meaningful.
"""
from __future__ import annotations

import math
import threading
import time
from typing import Dict, List, Tuple

from . import config

MODES = ("count", "recent")


def basic_score(count: int) -> float:
    return float(count)


def enhanced_score(count: int, decayed_recent: float) -> float:
    return math.log10(1.0 + count) + config.RECENCY_BOOST * decayed_recent


class RecencyTracker:
    """Per-query exponentially-decayed counter of recent searches.

    Stored lazily: each entry keeps (decayed_value, last_update_ts). The value is
    decayed on read/write by 0.5 ** (elapsed / half_life), so no background sweep
    is needed and memory stays proportional to recently-active queries.
    """

    def __init__(self, half_life: float = config.RECENCY_HALF_LIFE) -> None:
        self.half_life = half_life
        self._data: Dict[str, Tuple[float, float]] = {}
        self._lock = threading.Lock()

    def _decay(self, value: float, last: float, now: float) -> float:
        if value <= 0:
            return 0.0
        elapsed = now - last
        if elapsed <= 0:
            return value
        return value * (0.5 ** (elapsed / self.half_life))

    def record(self, query: str, now: float | None = None) -> None:
        now = time.time() if now is None else now
        with self._lock:
            value, last = self._data.get(query, (0.0, now))
            value = self._decay(value, last, now) + 1.0
            self._data[query] = (value, now)

    def score(self, query: str, now: float | None = None) -> float:
        now = time.time() if now is None else now
        with self._lock:
            entry = self._data.get(query)
            if entry is None:
                return 0.0
            return self._decay(entry[0], entry[1], now)

    def active_queries(self, now: float | None = None, floor: float = 0.01) -> List[Tuple[str, float]]:
        """Currently-active queries with their decayed scores (above ``floor``)."""
        now = time.time() if now is None else now
        out = []
        with self._lock:
            for query, (value, last) in self._data.items():
                decayed = self._decay(value, last, now)
                if decayed >= floor:
                    out.append((query, decayed))
        return out
