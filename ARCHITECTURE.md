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

## Design alignment with the HLD course

This implementation deliberately follows the approach taught in the Scaler HLD
"Search Typeahead" and "Caching" case studies. The mapping:

### Why the *cache* is a hash-map on the full prefix, not a sharded Trie
The course's key insight: a **Trie cannot be sharded by consistent hashing**,
because a node and its descendants ("wh" → "why" → "whys") must live together —
that parent/child dependency forces related prefixes onto the same shard and
creates hot shards. The recommended structure for the **distributed serving
layer** is therefore a plain **key→value map: `prefix → top-K suggestions`**,
sharded by **consistent hashing on the full prefix string** (random, even spread,
add a node and only ~1/N of keys remap).

That is exactly this system's cache layer (`cache/` + key `"<mode>:<prefix>"`).
The Trie here is only the **local in-memory source index** used to (re)compute a
prefix's top-K on a cache miss — not the distributed/sharded structure. So we get
the Trie's fast prefix computation locally *and* the hash-map's clean sharding for
the serving tier.

### Update only on a "significant difference" (threshold refresh)
The course stresses you should **not** rewrite the suggestion store on every
search — only when a count changes enough to alter ranking. Implemented in
`service._should_refresh`: a query's cached prefixes are invalidated only when its
count grows past `CACHE_REFRESH_REL` (relative) / `CACHE_REFRESH_ABS` (absolute)
since the last refresh; **new queries always refresh** so they appear immediately.
A single search on a query with millions of hits no longer churns the cache.

### Batching vs sampling (two ways to cut write load)
- **Batching (default):** buffer + aggregate by query, one flushed write per
  window — lossless, eventual consistency. (`app/batch.py`)
- **Sampling (optional, `SEARCH_SAMPLE_RATE`):** the course's *Law of Large
  Numbers* trick — process a fraction of events, scaling each up by `1/rate` so
  counts stay proportional and ranking is preserved. Trades exactness for far less
  processing at extreme scale. Off by default (`rate = 1.0`).

### Cache stampede / thundering herd
The Caching case study's headline gotcha: when a hot key's TTL expires, every
concurrent request misses and recomputes at once, hammering the backend. Guarded
here with **single-flight** (`service._stripe_for` lock striping): concurrent
misses for the same prefix recompute **once**; the rest read the freshly filled
entry. (A write-around cron that proactively rebuilds hot prefixes is the
heavier-duty alternative the course also covers.)

### Message queue mapping
In production, search events flow Search-service → **Kafka** → typeahead
consumer, decoupling the teams. The in-process `BatchWriter` buffer is the local
stand-in for that durable queue + consumer.

### Scale reasoning (orders of magnitude, from the case study)
- ~1–2 B daily users; ~**200 K searches/sec**; ~**2 M typeahead reqs/sec**
  (one per keystroke) — high on **both** read and write.
- ~20 B searches/day, ~10% unique, ~20 bytes/row → ~**40 GB/day**, ~**320 TB / 20 yr**.
- At ~500 GB/server that's ~**640+ shards**; consistent hashing on the full prefix
  spreads them evenly.
- Latency: suggestions must feel instant; the cache (this design's hash-map tier)
  absorbs the read storm, and batching keeps the write tier ~1000× lighter.
