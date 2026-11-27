"""Per-symbol CSV cache: data/cache/<cache_name>.csv, one row per trading day."""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from .source import OHLCV_COLUMNS, empty_frame, normalise

# If a re-fetched overlapping bar differs from the cached one by more than this,
# history was retroactively adjusted (split / bonus) and the cache must be rebuilt.
ADJUSTMENT_TOLERANCE = 0.02


def cache_path(cache_dir: Path, cache_name: str) -> Path:
    return Path(cache_dir) / f"{cache_name}.csv"


def read_cache(path: Path) -> pd.DataFrame:
    if not Path(path).exists():
        return empty_frame()
    df = pd.read_csv(path, index_col="Date", parse_dates=["Date"])
    return normalise(df)


def write_cache(path: Path, df: pd.DataFrame) -> bool:
    """Write atomically. Returns True if the file content changed."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    out = df[OHLCV_COLUMNS].copy()
    out["Volume"] = out["Volume"].round().astype("Int64")
    text = out.to_csv(date_format="%Y-%m-%d", float_format="%.4f", lineterminator="\n")
    if path.exists() and path.read_text() == text:
        return False
    tmp = path.with_suffix(".csv.tmp")
    tmp.write_text(text)
    tmp.replace(path)
    return True


def needs_rebuild(cached: pd.DataFrame, fresh: pd.DataFrame) -> bool:
    """True if overlapping closes disagree beyond tolerance (corporate action)."""
    common = cached.index.intersection(fresh.index)
    if common.empty:
        return False
    old = cached.loc[common, "Close"]
    new = fresh.loc[common, "Close"]
    rel = ((new - old).abs() / old.abs()).max()
    return bool(rel > ADJUSTMENT_TOLERANCE)


def merge(cached: pd.DataFrame, fresh: pd.DataFrame) -> pd.DataFrame:
    """Append `fresh` to `cached`; on overlapping dates the fresh bar wins
    (this self-heals a provisional last bar)."""
    if cached.empty:
        return fresh.copy()
    if fresh.empty:
        return cached.copy()
    combined = pd.concat([cached[~cached.index.isin(fresh.index)], fresh])
    return combined.sort_index()
