"""Download and ingest the search-query dataset into the SQLite primary store.

Primary source: Norvig's word-frequency list (``count_1w.txt``, ~333k words with
real corpus frequency counts) — https://norvig.com/ngrams/count_1w.txt
Format per line: ``word<TAB>count``.

If the download fails (offline), a deterministic synthetic dataset of >100k
``query<TAB>count`` rows is generated so the system is always runnable.

Usage:
    python scripts/load_dataset.py            # download (or reuse) + ingest
    python scripts/load_dataset.py --force    # re-download / regenerate
    python scripts/load_dataset.py --synthetic  # skip download, generate
"""
from __future__ import annotations

import argparse
import itertools
import string
import sys
import urllib.request
from pathlib import Path

# Allow running as a plain script (python scripts/load_dataset.py).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config  # noqa: E402
from app.store import Store  # noqa: E402


def download_dataset(dest: Path) -> bool:
    """Download Norvig's count_1w.txt to ``dest``. Returns True on success."""
    print(f"Downloading dataset from {config.DATASET_URL} ...")
    try:
        req = urllib.request.Request(
            config.DATASET_URL, headers={"User-Agent": "typeahead-assignment/1.0"}
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = resp.read()
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        print(f"Saved {len(data):,} bytes to {dest}")
        return True
    except Exception as exc:  # noqa: BLE001 - any failure -> fall back
        print(f"Download failed ({exc}); will generate a synthetic dataset.")
        return False


def generate_synthetic(dest: Path, n: int) -> None:
    """Generate >= n deterministic 'query<TAB>count' rows (offline fallback)."""
    print(f"Generating synthetic dataset of >= {n:,} rows at {dest} ...")
    dest.parent.mkdir(parents=True, exist_ok=True)
    letters = string.ascii_lowercase
    written = 0
    with dest.open("w", encoding="utf-8") as fh:
        # 3- and 4-letter combinations give 26^3 + 26^4 ~= 475k unique tokens.
        for length in (3, 4):
            for combo in itertools.product(letters, repeat=length):
                word = "".join(combo)
                # Pseudo count: deterministic, varied, heavier for shorter words.
                count = (hash(word) & 0xFFFF) + (10000 if length == 3 else 100)
                fh.write(f"{word}\t{count}\n")
                written += 1
                if written >= n + 50000:  # comfortably above the minimum
                    print(f"Generated {written:,} rows.")
                    return
    print(f"Generated {written:,} rows.")


def parse_rows(path: Path):
    """Yield (query, count) from a 'token<whitespace>count' file."""
    with path.open("r", encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            parts = line.split("\t") if "\t" in line else line.split()
            if len(parts) < 2:
                continue
            query = parts[0].strip().lower()
            try:
                count = int(parts[1])
            except ValueError:
                continue
            if query:
                yield query, count


def main() -> int:
    parser = argparse.ArgumentParser(description="Load typeahead dataset into SQLite.")
    parser.add_argument("--force", action="store_true", help="re-download/regenerate")
    parser.add_argument(
        "--synthetic", action="store_true", help="skip download, generate synthetic"
    )
    args = parser.parse_args()

    dataset_path = config.DATASET_PATH

    if args.force and dataset_path.exists():
        dataset_path.unlink()

    if not dataset_path.exists():
        ok = False if args.synthetic else download_dataset(dataset_path)
        if not ok:
            generate_synthetic(dataset_path, config.MIN_DATASET_ROWS)
    else:
        print(f"Reusing existing dataset at {dataset_path}")

    # Fresh DB on (re)load so counts start from the dataset baseline.
    if config.DB_PATH.exists():
        config.DB_PATH.unlink()

    store = Store()
    print("Ingesting into SQLite ...")
    total = store.bulk_insert(parse_rows(dataset_path))
    rows = store.count_rows()
    store.close()

    print(f"Ingested {total:,} rows; table now has {rows:,} distinct queries.")
    if rows < config.MIN_DATASET_ROWS:
        print(
            f"WARNING: only {rows:,} rows (< required {config.MIN_DATASET_ROWS:,}). "
            "Re-run with --synthetic to top up."
        )
        return 1
    print("Dataset load complete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
