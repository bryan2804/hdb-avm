"""Download the full HDB resale dataset from data.gov.sg as one CSV.

A full refresh, not an incremental merge: it needs a few requests instead of
dozens (the paged API returns 429 after a few rapid calls), and it also picks up
sales registered late in a month that was already partly downloaded.

Usage:
    python3 src/fetch_data.py
"""

import io
import time
from pathlib import Path

import pandas as pd
import requests

DATASET_ID = "d_8b84c4ee58e3cfc0ece0d773c8ca6abc"
API_URL = f"https://api-open.data.gov.sg/v1/public/api/datasets/{DATASET_ID}"
RAW_PATH = "data/resale-flat-prices.csv"
RETRY_WAITS = [10, 20, 40, 60]  # seconds
COLUMNS = [
    "month", "town", "flat_type", "block", "street_name", "storey_range",
    "floor_area_sqm", "flat_model", "lease_commence_date", "remaining_lease",
    "resale_price",
]


def get_with_retry(url: str, timeout: int = 60) -> requests.Response:
    """GET, waiting and retrying on rate limits, server errors and dropped connections."""
    for wait in [*RETRY_WAITS, None]:
        try:
            resp = requests.get(url, timeout=timeout)
            if resp.status_code != 429 and resp.status_code < 500:
                resp.raise_for_status()
                return resp
            problem = f"HTTP {resp.status_code}"
        except (requests.ConnectionError, requests.Timeout) as exc:
            problem = type(exc).__name__
        if wait is None:
            raise RuntimeError(f"data.gov.sg still failing after retries: {problem}")
        print(f"  {problem}; retrying in {wait}s")
        time.sleep(wait)


def download() -> pd.DataFrame:
    """Ask data.gov.sg to prepare the CSV, wait until it is ready, then read it."""
    data = get_with_retry(f"{API_URL}/initiate-download").json().get("data") or {}
    for wait in RETRY_WAITS:
        if data.get("url"):
            break
        time.sleep(wait)
        data = get_with_retry(f"{API_URL}/poll-download").json().get("data") or {}
    if not data.get("url"):
        raise RuntimeError(f"No download link from data.gov.sg: {data}")
    return pd.read_csv(io.BytesIO(get_with_retry(data["url"], timeout=120).content))


def validate(new: pd.DataFrame, existing: pd.DataFrame | None) -> None:
    """Refuse a truncated or malformed download rather than train on it."""
    if list(new.columns) != COLUMNS:
        raise ValueError(f"Unexpected columns: {list(new.columns)}")
    if new.isna().any().any() or not (new["resale_price"] > 0).all():
        raise ValueError("Download has missing values or non-positive prices")
    if existing is not None and (
        len(new) < 0.99 * len(existing) or new["month"].max() < existing["month"].max()
    ):
        raise ValueError(f"Download looks truncated: {len(new):,} rows vs {len(existing):,}")


def update_dataset(path: str | Path = RAW_PATH) -> None:
    path = Path(path)
    existing = pd.read_csv(path) if path.exists() else None
    new = download()
    validate(new, existing)
    new = new.sort_values("month", kind="stable").reset_index(drop=True)
    new.to_csv(path, index=False)
    before = 0 if existing is None else len(existing)
    print(f"Saved {len(new):,} rows (was {before:,}). Latest month: {new['month'].max()}")


if __name__ == "__main__":
    update_dataset()
