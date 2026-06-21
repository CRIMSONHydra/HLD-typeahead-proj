# API Reference

Base URL (local): `http://localhost:8000`. Interactive docs are also available at
`/docs` (Swagger) when the server is running.

All prefixes/queries are normalized server-side (trimmed + lowercased).

---

## `GET /suggest`
Typeahead suggestions for a prefix.

| Param  | Type   | Default | Description |
|--------|--------|---------|-------------|
| `q`    | string | `""`    | Prefix to autocomplete. Empty → empty list. |
| `mode` | string | `count` | `count` (by overall count) or `recent` (recency-aware). |

**200 response**
```json
{
  "prefix": "app",
  "suggestions": [
    {"query": "application", "count": 152776595},
    {"query": "apply", "count": 76341478}
  ],
  "source": "cache"
}
```
`source` is `"cache"` (served from the distributed cache) or `"trie"` (computed on
a miss, then cached). Returns at most 10 suggestions. No matches → empty list.

---

## `POST /search`
Dummy search submission. Records the query (buffered + aggregated by the batch
writer) and returns the expected payload.

**Request**
```json
{ "query": "apple" }
```

**200 response**
```json
{ "message": "Searched", "query": "apple", "count": 50551173 }
```
`message` is always `"Searched"` (per spec). `count` is a best-effort current
count (persisted + still-buffered increments).

---

## `GET /trending`
Top trending queries.

| Param  | Type   | Default | Description |
|--------|--------|---------|-------------|
| `mode` | string | `count` | `count` (overall most-searched) or `recent` (recency-aware blend). |

**200 response**
```json
{
  "mode": "recent",
  "items": [
    {"query": "pizza", "count": 3216547, "score": 23.17},
    {"query": "the", "count": 23135851162, "score": 10.36}
  ]
}
```

---

## `GET /cache/debug`
Show which cache node owns a prefix and whether it is currently cached. Does not
affect LRU order or hit/miss metrics.

| Param    | Type   | Default | Description |
|----------|--------|---------|-------------|
| `prefix` | string | `""`    | Prefix key to inspect. |
| `mode`   | string | `count` | Ranking-mode namespace (`count` / `recent`). |

**200 response**
```json
{
  "prefix": "app",
  "key": "count:app",
  "node": "cache-2",
  "hit": true,
  "cached_suggestions": [ {"query": "application", "count": 152776595} ]
}
```

---

## `GET /cache/stats`
Per-node cache statistics and the consistent-hashing ring distribution.

```json
{
  "nodes": [ {"node": "cache-0", "size": 120, "hits": 800, "misses": 200, "hit_rate": 0.8, "evictions": 0, "expirations": 3} ],
  "ring_distribution": {"cache-0": 150, "cache-1": 150, "cache-2": 150},
  "vnodes_per_node": 150
}
```

---

## `GET /metrics`
Process-wide metrics for the performance report.

```json
{
  "db": {"reads": 1, "writes": 2},
  "cache": {"hits": 3799, "misses": 1201, "hit_rate": 0.76},
  "searches_submitted": 2000,
  "latency": {"suggest": {"count": 5000, "p50_ms": 0.039, "p95_ms": 0.223, "p99_ms": 2.215, "max_ms": 22.175}},
  "batch": {"flushes": 2, "enqueued": 2000, "rows_written": 100, "currently_buffered": 0, "batch_size": 200, "flush_interval": 2.0},
  "write_reduction": {"searches": 2000, "db_writes": 2, "ratio": 1000.0}
}
```

---

## `GET /batch/stats`
Batch-writer statistics only (subset of `/metrics.batch`).

## `POST /batch/flush`
Force an immediate flush of buffered increments. Useful in demos/benchmarks to
settle pending writes. Returns `{"flushed_rows": <n>}`.

## `GET /health`
Liveness + index size: `{"status": "ok", "indexed_queries": 333333, "loaded": true}`.

## `GET /config`
Client-facing settings so the frontend uses the same source of truth.
```json
{ "min_prefix_chars": 1, "max_suggestions": 10, "indexed_queries": 333333 }
```
`min_prefix_chars` — suggestions are only served once the prefix reaches this
length (set via `TYPEAHEAD_MIN_PREFIX_CHARS`; the course recommends 3 to cut load).
The UI reads this and won't fire requests below it.

## `GET /`
Serves the single-page frontend (`static/index.html`). Static assets under
`/static/`.
