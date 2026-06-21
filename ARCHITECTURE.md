# Architecture

## Overview

The system separates three concerns that the assignment highlights:

1. **Reads (suggestions)** must be fast and absorb most traffic → a distributed
   in-memory cache in front of an in-memory prefix index.
2. **Writes (search counts)** must be reliable but cheap → a durable primary
   store fed by a batched, aggregating writer.
3. **Ranking** must support both popularity and recency.

```
                              HTTP (FastAPI)
   GET /suggest?q=&mode=   POST /search    GET /trending?mode=   GET /cache/debug   GET /metrics
            │                   │                   │                   │                │
            ▼                   ▼                   ▼                   ▼                ▼
   ┌──────────────────────────────────────────────────────────────────────────────────────┐
   │                                 TypeaheadService                                       │
   │                                                                                        │
   │   suggest()                       submit_search()              trending()              │
   │      │                                 │                           │                   │
   │      ▼                                 ▼                           ▼                   │
   │  DistributedCache              RecencyTracker (decay)        count: Store.top_n         │
   │   ├─ ConsistentHashRing  ──┐    + BatchWriter.enqueue        recent: blend pop+recency  │
   │   └─ CacheNode × N (LRU+TTL)│         │                                                 │
   │      │  miss                │         │ buffer aggregates by query                      │
   │      ▼                      │         ▼ (size or interval trigger)                      │
   │   Trie (prefix → top-by-count pool)   BatchWriter.flush() ──┐                           │
   │      ▲                                                      │ one txn / flush           │
   │      └──────────── refresh counts ◀──────────────────────  ▼                           │
   │                                                        SQLite (primary store: truth)    │
   └──────────────────────────────────────────────────────────────────────────────────────┘
```

## Components

### Primary store — `app/store.py` (SQLite)
The durable source of truth: a single `queries(query PK, count, last_searched)`
table in WAL mode. It supports bulk ingest (dataset load), a single-transaction
`apply_increments(aggregated)` used by the batch writer, and `top_n` for trending.
Every physical read/write is counted in `metrics` so the report can show DB load.

### Prefix index — `app/trie.py` (Trie)
Built in memory from the store on startup. Each terminal node holds a query's
count. A lookup walks to the prefix node in `O(len(prefix))`, then returns a
**memoised candidate pool**: the top-N (default 100) descendant queries by count,
found by a one-time subtree DFS and cached on the node. Updating a query's count
clears the pools along its path so they recompute lazily.

> **Why a pool, not just top-10?** Suggestions need only 10, but the
> recency-aware mode re-ranks candidates. Keeping the top-100-by-count pool lets
> the ranker reorder by recency without missing strong candidates — a
> retrieve-by-popularity-then-re-rank pattern.

### Distributed cache — `app/cache/`
- **`node.py` — CacheNode:** an independent LRU store with per-entry TTL and
  hit/miss/eviction/expiration counters. In production each node would be a
  separate Redis/Memcached instance; here they are in-process objects.
- **`ring.py` — ConsistentHashRing:** each node is hashed onto a 128-bit ring at
  `vnodes` (default 150) **virtual** positions (md5 of `node#i`). A key is owned
  by the first node clockwise from `md5(key)` (binary search). Virtual nodes keep
  the key distribution even and limit re-mapping when nodes are added/removed.
- **`manager.py` — DistributedCache:** routes `get`/`set`/`invalidate(key)` to the
  owning node, records global hit/miss, and powers `/cache/debug` (which node owns
  a prefix, hit or miss) and `/cache/stats` (ring distribution + per-node stats).

**Cache key** is `"<mode>:<normalized-prefix>"` so the two ranking modes never
collide. **Invalidation:** when a query's count changes, every prefix of that
query (up to `MAX_PREFIX_LEN`), in both modes, is dropped — those are exactly the
cached suggestion lists that could change.

### Ranking — `app/ranking.py`
- **`count` (basic):** score = overall count. Trending = `store.top_n`.
- **`recent` (enhanced):** `score = log10(1+count) + RECENCY_BOOST · decayed_recent`.
  `RecencyTracker` keeps a per-query exponentially-decayed search counter
  (half-life configurable). `log10` puts the huge historical counts on the same
  scale as the small recent-hit counts so the recency term matters. Because the
  recent term **decays**, a query that surged once falls back to its historical
  baseline as activity ages — it is not permanently over-ranked. Decay is computed
  lazily on read/write (no background sweep), so memory tracks active queries only.

### Batch writer — `app/batch.py`
`POST /search` records recency immediately (cheap, in-memory) and **enqueues** the
count increment. A background thread aggregates increments **by query** and
flushes when the buffer hits `BATCH_SIZE` (distinct queries) or every
`FLUSH_INTERVAL` seconds — applying all increments in one `apply_increments`
transaction, then refreshing the Trie and invalidating the affected cache keys.
Repeated queries within a window collapse into a single write, which is where the
order-of-magnitude write reduction comes from.

## Request flows

**Suggest (`GET /suggest?q=app&mode=count`)**
1. Normalize prefix (trim + lowercase). Empty → `[]`.
2. Look up `count:app` in the cache (consistent-hash routed). Hit → return.
3. Miss → Trie candidate pool → take top 10 (`count`) or re-rank by recency
   (`recent`) → store in cache → return.

**Search (`POST /search {"query":"Apple"}`)**
1. Normalize → `apple`. Record recency. Enqueue `+1` into the batch buffer.
2. Return `{"message":"Searched", ...}` immediately (best-effort count =
   persisted + buffered).
3. Later: batch flush persists the increment, refreshes the Trie, invalidates
   `count:a..apple` and `recent:a..apple` cache keys.

## Failure & consistency notes
- **Durability vs latency:** buffered-but-unflushed increments are lost on hard
  crash (at-most-once). Acceptable for popularity counts; graceful shutdown
  flushes. A WAL/durable queue would close the gap (see README).
- **Cache staleness:** suggestions can be briefly stale until invalidation /
  TTL (default 30s). Acceptable for typeahead.
- **Recency cache:** `recent` results are cached under TTL but scores decay
  continuously; TTL bounds the staleness and any search on the prefix invalidates
  it.

## Scaling the design (beyond the local demo)
- Cache nodes → real Redis instances; the consistent-hash ring is unchanged, so
  adding a node remaps only ~`1/N` of keys.
- Primary store → a replicated DB; the batch writer already shapes writes to be
  DB-friendly.
- Trie index → shard by first character / replicate read-only copies behind the
  cache.
