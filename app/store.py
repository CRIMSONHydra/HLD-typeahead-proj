"""SQLite primary data store for query counts.

This is the durable source of truth. The Trie is an in-memory index built from
it on startup; the distributed cache sits in front of the Trie. Every physical
read/write is counted so the performance report can show DB load and the write
reduction achieved by batching (M6).
"""
from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from typing import Iterable, List, Tuple

from . import config, metrics


class Store:
    def __init__(self, db_path: Path = config.DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        # check_same_thread=False: the background batch writer (M6) writes too.
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS queries (
                    query           TEXT PRIMARY KEY,
                    count           INTEGER NOT NULL DEFAULT 0,
                    last_searched   REAL NOT NULL DEFAULT 0
                )
                """
            )
            self._conn.commit()

    # -- bulk ingest (dataset loader) --------------------------------------
    def bulk_insert(self, rows: Iterable[Tuple[str, int]], batch: int = 5000) -> int:
        total = 0
        buf: List[Tuple[str, int]] = []
        with self._lock:
            cur = self._conn.cursor()
            for query, count in rows:
                buf.append((query, count))
                if len(buf) >= batch:
                    cur.executemany(
                        "INSERT OR REPLACE INTO queries(query, count, last_searched) "
                        "VALUES (?, ?, 0)",
                        buf,
                    )
                    total += len(buf)
                    buf.clear()
            if buf:
                cur.executemany(
                    "INSERT OR REPLACE INTO queries(query, count, last_searched) "
                    "VALUES (?, ?, 0)",
                    buf,
                )
                total += len(buf)
            self._conn.commit()
        return total

    def count_rows(self) -> int:
        with self._lock:
            metrics.record_db_read()
            row = self._conn.execute("SELECT COUNT(*) FROM queries").fetchone()
            return int(row[0])

    def load_all(self) -> Iterable[Tuple[str, int]]:
        """Stream every (query, count) for building the in-memory Trie."""
        with self._lock:
            metrics.record_db_read()
            cur = self._conn.execute("SELECT query, count FROM queries")
            for query, count in cur:
                yield query, count

    # -- writes ------------------------------------------------------------
    def apply_increments(self, increments: dict[str, int]) -> List[Tuple[str, int]]:
        """Apply aggregated per-query increments in a single transaction.

        Returns the resulting ``(query, count)`` for each affected query so the
        caller can refresh the Trie. Counts as ONE physical batched write.
        """
        if not increments:
            return []
        now = time.time()
        results: List[Tuple[str, int]] = []
        with self._lock:
            cur = self._conn.cursor()
            for query, delta in increments.items():
                cur.execute(
                    """
                    INSERT INTO queries(query, count, last_searched)
                    VALUES (?, ?, ?)
                    ON CONFLICT(query) DO UPDATE SET
                        count = count + excluded.count,
                        last_searched = excluded.last_searched
                    """,
                    (query, delta, now),
                )
            self._conn.commit()
            metrics.record_db_write()  # one batched write regardless of #queries
            for query in increments:
                row = self._conn.execute(
                    "SELECT count FROM queries WHERE query = ?", (query,)
                ).fetchone()
                if row is not None:
                    results.append((query, int(row[0])))
        return results

    def top_n(self, n: int) -> List[Tuple[str, int, float]]:
        """Top-n queries by count (for trending). Returns (query, count, last)."""
        with self._lock:
            metrics.record_db_read()
            cur = self._conn.execute(
                "SELECT query, count, last_searched FROM queries "
                "ORDER BY count DESC LIMIT ?",
                (n,),
            )
            return [(q, int(c), float(t)) for q, c, t in cur.fetchall()]

    def close(self) -> None:
        with self._lock:
            self._conn.close()
