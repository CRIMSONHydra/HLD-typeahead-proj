# Search Typeahead System

A working, locally-runnable **search typeahead** system with a backend
data-systems focus, built for the HLD101 assignment *[SST-2028] Search Typeahead*.

As you type, it serves the top prefix-matching suggestions ranked by popularity.
Submitting a search updates query counts (via a batched writer), a distributed
in-memory cache routed by **consistent hashing** absorbs read load, and a
**trending** view offers both a popularity ranking and a recency-aware ranking.

```
 ┌─────────────┐   GET /suggest?q=    ┌──────────────────────────────────────┐
 │   Browser   │ ───────────────────▶ │ FastAPI                              │
 │  (vanilla   │   POST /search       │  ├─ DistributedCache (consistent hash)│
 │   JS, UI)   │ ◀─────────────────── │  ├─ Trie index (prefix → top queries) │
 └─────────────┘   GET /trending      │  ├─ RecencyTracker (decayed counts)   │
                                       │  └─ BatchWriter ──▶ SQLite (truth)    │
                                       └──────────────────────────────────────┘
```

See [ARCHITECTURE.md](ARCHITECTURE.md) for the full design, [API.md](API.md) for
the endpoint reference, and [PERFORMANCE.md](PERFORMANCE.md) for measured numbers.

## Features

- **Typeahead suggestions** — `GET /suggest?q=<prefix>`: up to 10 matches starting
  with the prefix, sorted by count; empty / mixed-case / no-match handled; UI is
  debounced.
- **Search submission** — `POST /search`: returns `{"message": "Searched"}` and
  updates the query's count (new queries are inserted).
- **Distributed cache** — N independent LRU+TTL cache nodes, keys routed by a
  consistent-hashing ring with virtual nodes; `GET /cache/debug` shows the owning
  node and hit/miss.
- **Trending** — `GET /trending`: `count` (basic, by overall searches) and
  `recent` (recency-aware) modes. `/suggest` supports both modes too.
- **Batch writes** — searches are buffered, aggregated by query, and flushed
  periodically in a single transaction instead of one write per request.
- **Metrics** — `GET /metrics`: p95 latency, cache hit rate, DB read/write counts,
  and the batch write-reduction ratio.

## Screenshots

**Live typeahead** — debounced suggestions for the prefix `ast`, ranked by count
with the matched prefix highlighted:

![Typeahead suggestions dropdown for the prefix "ast"](Screenshot%202026-06-22%20033349.png)

**Trending — Popular** — top queries by overall search count, with popularity bars:

![Trending in Popular mode showing the most-searched queries](Screenshot%202026-06-22%20033335.png)

**Trending — Recency-aware** — after searching `project`, it climbs the recency
ranking above stale giants; the `COMPUTED` chip shows the result came from the
Trie (a cache miss) rather than the cache:

![Trending in Recency-aware mode with the search-response and source chip](Screenshot%202026-06-22%20033326.png)

**Search submission** — submitting a brand-new query (`naverdo`) returns the dummy
`Searched` response and the query immediately tops the recency-aware trending:

![Search response for a new query and recency-aware trending](Screenshot%202026-06-22%20033307.png)

> The screenshot images live in the project root but are intentionally **not
> committed** to the repo.

## Requirements

- Python 3.10+ (the project is developed on 3.12)
- [`uv`](https://github.com/astral-sh/uv) (recommended) **or** plain `pip`

## Setup & run

### Using uv (recommended)

```bash
uv venv                                 # create the virtualenv
uv pip install -r requirements.txt      # install deps
uv run python scripts/load_dataset.py   # download + ingest the dataset
uv run uvicorn app.main:app --port 8000 # run the server
```

### Using pip

```bash
python -m venv .venv
. .venv/Scripts/activate        # Windows;  source .venv/bin/activate on macOS/Linux
pip install -r requirements.txt
python scripts/load_dataset.py
uvicorn app.main:app --port 8000
```

Then open <http://localhost:8000>.

## Dataset

- **Source:** [Peter Norvig's word-frequency list `count_1w.txt`](https://norvig.com/ngrams/count_1w.txt)
  — ~333,000 tokens with real corpus frequency counts. Format: `word<TAB>count`.
- `scripts/load_dataset.py` downloads it, parses it, and bulk-loads it into the
  SQLite store (`data/typeahead.db`). Counts satisfy the ≥100,000-row requirement.
- **Offline:** if the download fails, the script generates a deterministic
  synthetic dataset (>100k rows) so the system always runs.
- Re-run with `--force` to re-download or `--synthetic` to skip the download.

## Try it from the command line

```bash
curl "http://localhost:8000/suggest?q=app"
curl -X POST http://localhost:8000/search -H "Content-Type: application/json" -d '{"query":"apple"}'
curl "http://localhost:8000/cache/debug?prefix=app"
curl "http://localhost:8000/trending?mode=recent"
curl "http://localhost:8000/metrics"
```

## Performance report

With the server running:

```bash
uv run python scripts/benchmark.py --base-url http://127.0.0.1:8000
```

This drives suggestion + search traffic and writes [PERFORMANCE.md](PERFORMANCE.md)
(latency percentiles, cache hit rate, write-reduction ratio). On the dev machine:
**~76% cache hit rate**, **sub-millisecond server-side p95**, and a **1000× write
reduction** (2,000 searches → 2 physical DB writes).

## Configuration

All tunables live in [app/config.py](app/config.py) and are overridable via
environment variables — e.g. cache node count (`TYPEAHEAD_CACHE_NODES`), TTL
(`TYPEAHEAD_CACHE_TTL`), batch size (`TYPEAHEAD_BATCH_SIZE`), flush interval
(`TYPEAHEAD_FLUSH_INTERVAL`), recency half-life (`TYPEAHEAD_RECENCY_HALF_LIFE`),
cache-refresh threshold (`TYPEAHEAD_CACHE_REFRESH_REL` / `_ABS`), the optional
sampling rate (`TYPEAHEAD_SAMPLE_RATE`), and the minimum prefix length before
suggestions are served (`TYPEAHEAD_MIN_PREFIX_CHARS`, default 1; the course
suggests 3 to cut load — the UI reads this via `/config` and adapts).

## Design choices aligned with the HLD course

The design follows the Scaler HLD "Search Typeahead" and "Caching" case studies —
see [ARCHITECTURE.md](ARCHITECTURE.md#design-alignment-with-the-hld-course) for the
full reasoning. In short:

- **Distributed serving layer is a hash-map (`prefix → top-K`) sharded by
  consistent hashing on the full prefix** — the course's point that a Trie can't
  be cleanly sharded. The Trie here is only the local source index for cache
  misses.
- **Refresh-on-significant-difference:** cached suggestions are invalidated only
  when a count change is large enough to matter (new queries always refresh).
- **Cache-stampede protection:** single-flight on misses so a hot prefix is
  recomputed once, not by every concurrent request.
- **Batching (default) or sampling (optional):** two write-load reducers — lossless
  aggregation, or the Law-of-Large-Numbers sampling knob.
- **Batch buffer ≈ Kafka:** in production, search events flow through a durable
  queue to a typeahead consumer; the in-process buffer is the local stand-in.

## Batch-write failure trade-off

Increments are acknowledged as soon as they are buffered and flushed
asynchronously. If the process crashes with a non-empty buffer, those increments
are lost (at-most-once for the un-flushed window). This is an intentional trade
for popularity counts: losing a handful of increments is far cheaper than a
synchronous DB write per search. Graceful shutdown flushes the buffer, so only a
hard crash within one flush window is exposed; a fully durable variant would put
a write-ahead log / durable queue (e.g. Kafka) in front of the writer.

## Project layout

```
app/
  main.py        FastAPI app + endpoints           cache/
  service.py     orchestration (Trie+cache+batch)    node.py     LRU+TTL cache node
  trie.py        prefix index, top-by-count pools     ring.py     consistent-hash ring
  store.py       SQLite primary store                 manager.py  routing + invalidation
  ranking.py     basic + recency-aware scoring
  batch.py       buffered, aggregated batch writer
  metrics.py     latency / cache / DB counters
  config.py      tunables
static/          index.html, app.js, styles.css (frontend)
scripts/         load_dataset.py, benchmark.py
```
