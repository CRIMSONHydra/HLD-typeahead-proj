"""Batch writer for search-count updates.

Instead of writing to the primary store synchronously on every search (one
physical write per request), submitted searches are buffered and **aggregated by
query** in memory. A background thread flushes the buffer when it reaches
``BATCH_SIZE`` or every ``FLUSH_INTERVAL`` seconds, applying all increments in a
single transaction. Repeated queries within a window collapse into one write.

This cuts write volume dramatically under load (see PERFORMANCE.md).

Failure trade-off: increments sitting in the buffer when the process crashes are
lost (at-most-once for the un-flushed window). That is acceptable for popularity
counts — the cost of losing a few increments is far lower than a synchronous
write per search. A durable variant would use a write-ahead log / durable queue
(e.g. Kafka) before acknowledging. Flushing on graceful shutdown bounds the
exposure to hard crashes only.
"""
from __future__ import annotations

import threading
from typing import Callable, Dict, List, Tuple

from . import config


class BatchWriter:
    def __init__(
        self,
        flush_fn: Callable[[Dict[str, int]], List[Tuple[str, int]]],
        on_applied: Callable[[List[Tuple[str, int]]], None],
        batch_size: int = config.BATCH_SIZE,
        flush_interval: float = config.FLUSH_INTERVAL,
    ) -> None:
        # flush_fn: persists aggregated increments -> returns (query, new_count).
        # on_applied: applies side effects (Trie refresh + cache invalidation).
        self._flush_fn = flush_fn
        self._on_applied = on_applied
        self.batch_size = batch_size
        self.flush_interval = flush_interval

        self._buffer: Dict[str, int] = {}
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

        # Stats for the performance report.
        self.flushes = 0
        self.enqueued = 0      # logical searches buffered
        self.written = 0       # aggregated rows actually written

    # -- public API ---------------------------------------------------------
    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="batch-writer", daemon=True)
        self._thread.start()

    def enqueue(self, query: str, delta: int = 1) -> int:
        """Buffer an increment. Returns this query's currently-buffered (pending)
        delta so callers can show a best-effort live count. Triggers an immediate
        flush once the buffer reaches ``batch_size``."""
        with self._lock:
            self._buffer[query] = self._buffer.get(query, 0) + delta
            self.enqueued += delta
            pending = self._buffer[query]
            should_flush = len(self._buffer) >= self.batch_size
        if should_flush:
            self._wake.set()
        return pending

    def pending(self, query: str) -> int:
        with self._lock:
            return self._buffer.get(query, 0)

    def flush(self) -> int:
        """Flush the buffer now. Returns number of aggregated rows written."""
        with self._lock:
            if not self._buffer:
                return 0
            snapshot = self._buffer
            self._buffer = {}
        results = self._flush_fn(snapshot)  # single batched DB write
        self._on_applied(results)
        self.flushes += 1
        self.written += len(snapshot)
        return len(snapshot)

    def stop(self) -> None:
        """Stop the background thread after a final flush (graceful shutdown)."""
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=self.flush_interval + 2)
            self._thread = None
        self.flush()

    def stats(self) -> dict:
        with self._lock:
            buffered = len(self._buffer)
        return {
            "flushes": self.flushes,
            "enqueued": self.enqueued,
            "rows_written": self.written,
            "currently_buffered": buffered,
            "batch_size": self.batch_size,
            "flush_interval": self.flush_interval,
        }

    # -- background loop ----------------------------------------------------
    def _run(self) -> None:
        while not self._stop.is_set():
            # Wake on either the interval timeout or an explicit size-trigger.
            self._wake.wait(timeout=self.flush_interval)
            self._wake.clear()
            try:
                self.flush()
            except Exception as exc:  # noqa: BLE001 - keep the writer alive
                print(f"[batch-writer] flush error: {exc}")
