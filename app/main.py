"""FastAPI application for the Search Typeahead System.

Wires the service layer to HTTP endpoints. Endpoints are added milestone by
milestone: M1 = GET /suggest (+ health), later milestones add /search, /trending,
/cache/debug, /metrics, and the static frontend.
"""
from __future__ import annotations

import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import config, metrics
from .models import (
    CacheDebugResponse,
    SearchRequest,
    SearchResponse,
    Suggestion,
    SuggestResponse,
    TrendingItem,
    TrendingResponse,
)
from .service import TypeaheadService, normalize

STATIC_DIR = config.BASE_DIR / "static"

service = TypeaheadService()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Build the in-memory Trie index from the primary store on startup.
    rows = service.load_index()
    print(f"[startup] Trie index built from primary store: {rows:,} queries")
    if rows == 0:
        print(
            "[startup] WARNING: index is empty. Run "
            "`python scripts/load_dataset.py` first."
        )
    service.start()  # start the batch writer (M6)
    yield
    service.stop()  # flush buffered writes on shutdown


app = FastAPI(title="Search Typeahead System", version="0.1.0", lifespan=lifespan)


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "indexed_queries": service.trie.size, "loaded": service.loaded}


@app.get("/config")
def client_config() -> dict:
    """Client-facing config so the frontend uses the same source of truth."""
    return {
        "min_prefix_chars": config.MIN_PREFIX_CHARS,
        "max_suggestions": config.MAX_SUGGESTIONS,
        "indexed_queries": service.trie.size,
    }


@app.get("/suggest", response_model=SuggestResponse)
def suggest(
    q: str = Query("", description="prefix to autocomplete"),
    mode: str = Query("count", description="ranking mode: 'count' (basic) or 'recent' (recency-aware)"),
) -> SuggestResponse:
    start = time.perf_counter()
    pairs, source = service.suggest(q, mode=mode)
    suggestions = [Suggestion(query=query, count=count) for query, count in pairs]
    metrics.record_latency("suggest", (time.perf_counter() - start) * 1000.0)
    return SuggestResponse(prefix=normalize(q), suggestions=suggestions, source=source)


# -- Trending (M5) ----------------------------------------------------------
@app.get("/trending", response_model=TrendingResponse)
def trending(
    mode: str = Query("count", description="'count' (basic) or 'recent' (recency-aware)"),
) -> TrendingResponse:
    start = time.perf_counter()
    rows = service.trending(mode=mode)
    items = [TrendingItem(query=q, count=c, score=round(s, 4)) for q, c, s in rows]
    metrics.record_latency("trending", (time.perf_counter() - start) * 1000.0)
    used = mode if mode in ("count", "recent") else "count"
    return TrendingResponse(mode=used, items=items)


@app.post("/search", response_model=SearchResponse)
def search(req: SearchRequest) -> SearchResponse:
    """Dummy search submission. Records the query (updating its count) and
    returns the expected ``{"message": "Searched"}`` payload."""
    start = time.perf_counter()
    new_count = service.submit_search(req.query)
    metrics.record_latency("search", (time.perf_counter() - start) * 1000.0)
    return SearchResponse(query=normalize(req.query), count=new_count)


# -- Cache (M4) -------------------------------------------------------------
@app.get("/cache/debug", response_model=CacheDebugResponse)
def cache_debug(
    prefix: str = Query("", description="prefix key to inspect"),
    mode: str = Query("count", description="ranking mode namespace: 'count' or 'recent'"),
) -> CacheDebugResponse:
    """Show which cache node owns this prefix and whether it is a live hit."""
    mode = mode if mode in ("count", "recent") else "count"
    key = f"{mode}:{normalize(prefix)}"
    info = service.cache.debug(key)
    cached_pairs = service.cache.node_for(key).get(key) if info["hit"] else None
    cached = (
        [Suggestion(query=q, count=c) for q, c in cached_pairs]
        if cached_pairs is not None
        else None
    )
    return CacheDebugResponse(
        prefix=normalize(prefix), key=key, node=info["node"], hit=info["hit"],
        cached_suggestions=cached,
    )


@app.get("/cache/stats")
def cache_stats() -> dict:
    """Per-node stats and consistent-hashing ring distribution."""
    return service.cache.stats()


@app.get("/metrics")
def get_metrics() -> dict:
    snap = metrics.snapshot()
    snap["batch"] = service.batch.stats()
    # Write reduction = logical searches collapsed into far fewer physical writes.
    writes = snap["db"]["writes"]
    snap["write_reduction"] = {
        "searches": snap["searches_submitted"],
        "db_writes": writes,
        "ratio": round(snap["searches_submitted"] / writes, 2) if writes else None,
    }
    return snap


@app.get("/batch/stats")
def batch_stats() -> dict:
    return service.batch.stats()


@app.post("/batch/flush")
def batch_flush() -> dict:
    """Force a flush (useful for the demo/benchmark to settle pending writes)."""
    written = service.batch.flush()
    return {"flushed_rows": written}


# -- Frontend (M2) ----------------------------------------------------------
@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


# Serve CSS/JS assets. Mounted last so it never shadows the API routes above.
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
