"""Performance benchmark + report generator.

Drives a running server with realistic traffic and reports:
  * suggestion latency (p50/p95/p99) measured client-side
  * cache hit rate (server-side, from /metrics)
  * write reduction from batching (logical searches vs physical DB writes)

It then writes the numbers to PERFORMANCE.md.

Usage (server must be running):
    uvicorn app.main:app --port 8000        # in one terminal
    python scripts/benchmark.py             # in another

Options:
    --base-url URL         (default http://127.0.0.1:8000)
    --suggest-requests N   (default 5000)
    --search-requests N    (default 2000)
    --concurrency N        (default 16)
    --unique-queries N     (default 50)   distinct queries searched (drives aggregation)
"""
from __future__ import annotations

import argparse
import json
import random
import string
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import config  # noqa: E402


def _get(url: str):
    with urllib.request.urlopen(url, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _post(url: str, payload: dict):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}, method="POST"
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def percentile(values, pct):
    if not values:
        return 0.0
    s = sorted(values)
    k = max(0, min(len(s) - 1, int(round((pct / 100.0) * (len(s) - 1)))))
    return s[k]


def build_prefixes(n):
    """Mix of hot prefixes (repeat -> cache hits) and cold random ones."""
    hot = ["a", "ap", "app", "pro", "pre", "se", "sea", "th", "the", "co", "com", "in"]
    letters = string.ascii_lowercase
    out = []
    for _ in range(n):
        if random.random() < 0.7:  # 70% hot traffic -> exercises the cache
            out.append(random.choice(hot))
        else:
            out.append("".join(random.choice(letters) for _ in range(random.choice([2, 3]))))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8000")
    ap.add_argument("--suggest-requests", type=int, default=5000)
    ap.add_argument("--search-requests", type=int, default=2000)
    ap.add_argument("--concurrency", type=int, default=16)
    ap.add_argument("--unique-queries", type=int, default=50)
    args = ap.parse_args()

    base = args.base_url.rstrip("/")

    try:
        health = _get(f"{base}/health")
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: cannot reach server at {base} ({exc}).")
        print("Start it with:  uvicorn app.main:app --port 8000")
        return 1
    print(f"Server healthy: {health}")

    # --- Phase 1: suggestion latency + cache behaviour --------------------
    prefixes = build_prefixes(args.suggest_requests)
    latencies = []

    def do_suggest(p):
        start = time.perf_counter()
        _get(f"{base}/suggest?q={p}")
        return (time.perf_counter() - start) * 1000.0

    print(f"Phase 1: {args.suggest_requests} /suggest requests "
          f"(concurrency={args.concurrency}) ...")
    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        for ms in pool.map(do_suggest, prefixes):
            latencies.append(ms)
    suggest_wall = time.perf_counter() - t0
    qps = args.suggest_requests / suggest_wall if suggest_wall else 0

    # --- Phase 2: search submissions (drive batch aggregation) ------------
    queries = ["query%02d" % i for i in range(args.unique_queries)]
    search_targets = [random.choice(queries) for _ in range(args.search_requests)]

    def do_search(q):
        _post(f"{base}/search", {"query": q})

    print(f"Phase 2: {args.search_requests} /search submissions over "
          f"{args.unique_queries} unique queries ...")
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        list(pool.map(do_search, search_targets))

    # Settle pending writes so the write count is final.
    _post(f"{base}/batch/flush", {})
    time.sleep(0.5)

    metrics = _get(f"{base}/metrics")

    # --- Report ------------------------------------------------------------
    p50 = round(percentile(latencies, 50), 3)
    p95 = round(percentile(latencies, 95), 3)
    p99 = round(percentile(latencies, 99), 3)
    mx = round(max(latencies), 3)
    cache = metrics["cache"]
    wr = metrics["write_reduction"]
    batch = metrics["batch"]
    srv = metrics.get("latency", {}).get("suggest", {})
    srv_line = (
        f"| {srv.get('p50_ms', '-')} | {srv.get('p95_ms', '-')} | "
        f"{srv.get('p99_ms', '-')} | {srv.get('max_ms', '-')} |"
        if srv else "| - | - | - | - |"
    )

    report = f"""# Performance Report

Generated by `scripts/benchmark.py` against a local run.

## Workload
- Suggestion requests: **{args.suggest_requests:,}** (concurrency {args.concurrency}, ~70% hot prefixes)
- Search submissions: **{args.search_requests:,}** over **{args.unique_queries}** unique queries
- Indexed queries: **{health['indexed_queries']:,}**
- Cache: **{config.CACHE_NODES} nodes**, {config.CACHE_VNODES} vnodes each, TTL {config.CACHE_TTL_SECONDS}s
- Batch writer: size {batch['batch_size']}, interval {batch['flush_interval']}s

## Suggestion latency
End-to-end (client, includes HTTP + 16-thread contention against a single uvicorn worker):

| p50 | p95 | p99 | max | throughput |
|----:|----:|----:|----:|-----------:|
| {p50} | {p95} | {p99} | {mx} | {qps:,.0f} req/s |

Server-side compute (the typeahead engine itself, from `/metrics`), ms:

| p50 | p95 | p99 | max |
|----:|----:|----:|----:|
{srv_line}

## Cache (consistent-hashing distributed cache)
- Hits: **{cache['hits']:,}**, Misses: **{cache['misses']:,}**
- **Hit rate: {cache['hit_rate'] * 100:.1f}%**

## Write reduction (batch writes vs naive one-write-per-search)
- Logical searches: **{wr['searches']:,}**
- Physical DB writes: **{wr['db_writes']:,}**
- **Reduction ratio: {wr['ratio']}× fewer writes**
- Batch flushes: {batch['flushes']}, aggregated rows written: {batch['rows_written']:,}

## How to reproduce
```bash
python scripts/load_dataset.py
uvicorn app.main:app --port 8000
python scripts/benchmark.py --base-url http://127.0.0.1:8000
```

> Numbers vary by machine. The shape is what matters: sub-millisecond cached
> suggestions, a high cache hit rate under hot traffic, and one to two orders of
> magnitude fewer DB writes thanks to batching + aggregation.
"""

    out = config.BASE_DIR / "PERFORMANCE.md"
    out.write_text(report, encoding="utf-8")
    print("\n" + report)
    print(f"Wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
