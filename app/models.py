"""Pydantic response models for the typeahead API."""
from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel


class Suggestion(BaseModel):
    query: str
    count: int


class SuggestResponse(BaseModel):
    prefix: str
    suggestions: List[Suggestion]
    source: str = "trie"  # "cache" | "trie" — populated once caching lands (M4)


class SearchResponse(BaseModel):
    message: str = "Searched"


class TrendingItem(BaseModel):
    query: str
    count: int
    score: float


class TrendingResponse(BaseModel):
    mode: str
    items: List[TrendingItem]


class CacheDebugResponse(BaseModel):
    prefix: str
    key: str
    node: str
    hit: bool
    cached_suggestions: Optional[List[Suggestion]] = None
