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
    SearchRequest,
    SearchResponse,
    Suggestion,
    SuggestResponse,
)
from .service import TypeaheadService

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


@app.post("/search", response_model=SearchResponse)
def search(req: SearchRequest) -> SearchResponse:
    """Dummy search submission. Records the query (updating its count) and
    returns the expected ``{"message": "Searched"}`` payload."""
    start = time.perf_counter()
    new_count = service.submit_search(req.query)
    metrics.record_latency("search", (time.perf_counter() - start) * 1000.0)
    return SearchResponse(query=req.query.strip().lower(), count=new_count)


# -- Frontend (M2) ----------------------------------------------------------
@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


# Serve CSS/JS assets. Mounted last so it never shadows the API routes above.
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
