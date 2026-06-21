"""Process-wide metrics: latency samples (p95), cache hit rate, DB read/write counts.

Kept deliberately simple (in-process counters + a bounded latency sample list) so
the system runs locally with no external monitoring stack. Fully exposed via
``GET /metrics`` and used by the benchmark to report the batch-write reduction.
"""
from __future__ import annotations

import threading
from collections import defaultdict
from typing import Dict, List

from . import config

_lock = threading.Lock()

# DB physical operation counters.
_db_reads = 0
_db_writes = 0

# Cache hit/miss counters (populated in M4).
_cache_hits = 0
_cache_misses = 0

# Per-endpoint latency samples in milliseconds (bounded ring buffer).
_latencies: Dict[str, List[float]] = defaultdict(list)

# Logical search submissions seen (for naive-vs-batched write-reduction stats).
_searches_submitted = 0


def record_db_read(n: int = 1) -> None:
    global _db_reads
    with _lock:
        _db_reads += n


def record_db_write(n: int = 1) -> None:
    global _db_writes
    with _lock:
        _db_writes += n


def record_cache(hit: bool) -> None:
    global _cache_hits, _cache_misses
    with _lock:
        if hit:
            _cache_hits += 1
        else:
            _cache_misses += 1


def record_search() -> None:
    global _searches_submitted
    with _lock:
        _searches_submitted += 1


def record_latency(endpoint: str, ms: float) -> None:
    with _lock:
        samples = _latencies[endpoint]
        samples.append(ms)
        if len(samples) > config.LATENCY_SAMPLE_CAP:
            # Drop the oldest to keep memory bounded.
            del samples[0 : len(samples) - config.LATENCY_SAMPLE_CAP]


def _percentile(values: List[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = max(0, min(len(ordered) - 1, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return round(ordered[k], 3)


def snapshot() -> dict:
    with _lock:
        latency = {}
        for endpoint, samples in _latencies.items():
            if samples:
                latency[endpoint] = {
                    "count": len(samples),
                    "p50_ms": _percentile(samples, 50),
                    "p95_ms": _percentile(samples, 95),
                    "p99_ms": _percentile(samples, 99),
                    "max_ms": round(max(samples), 3),
                }
        total_cache = _cache_hits + _cache_misses
        hit_rate = (_cache_hits / total_cache) if total_cache else 0.0
        return {
            "db": {"reads": _db_reads, "writes": _db_writes},
            "cache": {
                "hits": _cache_hits,
                "misses": _cache_misses,
                "hit_rate": round(hit_rate, 4),
            },
            "searches_submitted": _searches_submitted,
            "latency": latency,
        }


def reset() -> None:
    """Reset all counters (used by the benchmark between phases)."""
    global _db_reads, _db_writes, _cache_hits, _cache_misses, _searches_submitted
    with _lock:
        _db_reads = 0
        _db_writes = 0
        _cache_hits = 0
        _cache_misses = 0
        _searches_submitted = 0
        _latencies.clear()
