"""Central tunables for the typeahead system.

Every value can be overridden with an environment variable so the system can be
re-tuned for the demo / benchmark without code changes.
"""
from __future__ import annotations

import os
from pathlib import Path

# --- Paths -----------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = Path(os.environ.get("TYPEAHEAD_DB", DATA_DIR / "typeahead.db"))
DATASET_PATH = Path(os.environ.get("TYPEAHEAD_DATASET", DATA_DIR / "count_1w.txt"))

# --- Dataset ---------------------------------------------------------------
# Norvig's word-frequency list: ~333k words with real frequency counts.
DATASET_URL = os.environ.get(
    "TYPEAHEAD_DATASET_URL", "https://norvig.com/ngrams/count_1w.txt"
)
MIN_DATASET_ROWS = int(os.environ.get("TYPEAHEAD_MIN_ROWS", "100000"))

# --- Suggestions -----------------------------------------------------------
MAX_SUGGESTIONS = int(os.environ.get("TYPEAHEAD_MAX_SUGGESTIONS", "10"))
# Longest prefix we build/cache/invalidate suggestion keys for.
MAX_PREFIX_LEN = int(os.environ.get("TYPEAHEAD_MAX_PREFIX_LEN", "20"))
# Per-prefix candidate pool size (top-by-count) that the ranker re-scores.
# Retrieve-by-popularity then re-rank: keeps lookups bounded yet recency-aware.
CANDIDATE_POOL = int(os.environ.get("TYPEAHEAD_CANDIDATE_POOL", "100"))

# --- Distributed cache (M4) ------------------------------------------------
CACHE_NODES = int(os.environ.get("TYPEAHEAD_CACHE_NODES", "3"))
CACHE_VNODES = int(os.environ.get("TYPEAHEAD_CACHE_VNODES", "150"))
CACHE_CAPACITY = int(os.environ.get("TYPEAHEAD_CACHE_CAPACITY", "5000"))  # entries per node
CACHE_TTL_SECONDS = float(os.environ.get("TYPEAHEAD_CACHE_TTL", "30"))

# --- Trending / recency (M5) ----------------------------------------------
TRENDING_SIZE = int(os.environ.get("TYPEAHEAD_TRENDING_SIZE", "10"))
# Half-life (seconds) for the recency-aware decay. Smaller => more recency-biased.
RECENCY_HALF_LIFE = float(os.environ.get("TYPEAHEAD_RECENCY_HALF_LIFE", "300"))
# Weight of the (decayed) recent-activity component vs the log-popularity base in
# the enhanced ranking. Higher => recent surges dominate historical popularity.
RECENCY_BOOST = float(os.environ.get("TYPEAHEAD_RECENCY_BOOST", "2.0"))

# --- Batch writes (M6) -----------------------------------------------------
BATCH_SIZE = int(os.environ.get("TYPEAHEAD_BATCH_SIZE", "200"))
FLUSH_INTERVAL = float(os.environ.get("TYPEAHEAD_FLUSH_INTERVAL", "2.0"))

# --- Metrics ---------------------------------------------------------------
LATENCY_SAMPLE_CAP = int(os.environ.get("TYPEAHEAD_LATENCY_CAP", "10000"))
