"""FastAPI application for the Search Typeahead System.

Wires the service layer to HTTP endpoints. Endpoints are added milestone by
milestone: M1 = GET /suggest (+ health), later milestones add /search, /trending,
/cache/debug, /metrics, and the static frontend.
"""
from __future__ import annotations

import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Query

from . import config, metrics
from .models import Suggestion, SuggestResponse
from .service import TypeaheadService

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
    yield


app = FastAPI(title="Search Typeahead System", version="0.1.0", lifespan=lifespan)


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "indexed_queries": service.trie.size, "loaded": service.loaded}


@app.get("/suggest", response_model=SuggestResponse)
def suggest(q: str = Query("", description="prefix to autocomplete")) -> SuggestResponse:
    start = time.perf_counter()
    pairs = service.suggest(q)
    suggestions = [Suggestion(query=query, count=count) for query, count in pairs]
    metrics.record_latency("suggest", (time.perf_counter() - start) * 1000.0)
    return SuggestResponse(prefix=q.strip().lower(), suggestions=suggestions)
