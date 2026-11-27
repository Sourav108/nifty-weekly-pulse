"""The data source. Everything vendor-specific lives in this file.

To swap providers, reimplement `fetch_history` (and `source_ticker` if the
provider names symbols differently). `fetch_history_batch` is an optional speed-up;
deleting its body down to the fallback loop keeps everything working.

Contract for both functions:
  * returns a DataFrame indexed by a tz-naive, midnight-normalised DatetimeIndex
    named "Date", columns exactly OHLCV_COLUMNS, sorted ascending, no all-NaN rows;
  * an unknown / delisted symbol returns an EMPTY frame (not an exception);
  * network-level errors may raise; the caller retries with backoff.
Prices are split-adjusted but NOT dividend-adjusted, so `Close` is the price
NSE printed that day.
"""
from __future__ import annotations

import logging
from datetime import date
from typing import Iterable

import pandas as pd

OHLCV_COLUMNS = ["Open", "High", "Low", "Close", "Volume"]
log = logging.getLogger(__name__)


def source_ticker(symbol: str) -> str:
    """NSE symbol -> provider ticker. Yahoo uses the '.NS' suffix for NSE equities."""
    return f"{symbol}.NS"


def empty_frame() -> pd.DataFrame:
    return pd.DataFrame(
        columns=OHLCV_COLUMNS, index=pd.DatetimeIndex([], name="Date"), dtype="float64"
    )


def normalise(df: pd.DataFrame) -> pd.DataFrame:
    """Coerce any provider frame into the contract shape."""
    if df is None or df.empty:
        return empty_frame()
    missing = [c for c in OHLCV_COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(f"source frame missing columns {missing}")
    out = df[OHLCV_COLUMNS].astype("float64")
    idx = pd.DatetimeIndex(out.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    out.index = idx.normalize().rename("Date")
    out = out.dropna(subset=["Close"])
    out = out[~out.index.duplicated(keep="last")].sort_index()
    return out


def drop_phantom_bars(df: pd.DataFrame) -> pd.DataFrame:
    """Drop flat (O=H=L=C), zero-volume bars: Yahoo's placeholder for "no data".

    Yahoo emits them on NSE holidays (2026-01-15) AND on real sessions it failed to
    capture (2025-03-18 for most Nifty names; it forward-fills the previous close).
    Either way the bar carries no information, and keeping it would inject a fake
    0% day: RSI sees no move, ATR's true range collapses, the volume average drops.
    Losing one session out of 200 moves a DMA negligibly, so dropping is the lesser
    harm. Index bars always have zero volume on Yahoo but are never flat, so survive."""
    if df.empty:
        return df
    flat = (df["Open"] == df["High"]) & (df["High"] == df["Low"]) & (df["Low"] == df["Close"])
    return df[~(flat & (df["Volume"].fillna(0) == 0))]


def _yf():
    import yfinance as yf  # imported lazily so tests never need the network stack

    return yf


def fetch_history(ticker: str, start: date | None = None, years: int = 3) -> pd.DataFrame:
    """Daily bars for one provider ticker from `start` (inclusive), or `years` back."""
    yf = _yf()
    kwargs = {"start": start.isoformat()} if start else {"period": f"{years}y"}
    raw = yf.Ticker(ticker).history(interval="1d", auto_adjust=False, actions=False, **kwargs)
    return drop_phantom_bars(normalise(raw))


def fetch_history_batch(
    tickers: Iterable[str], start: date | None = None, years: int = 3
) -> dict[str, pd.DataFrame]:
    """Many tickers in one request. Tickers with no data map to an empty frame."""
    tickers = list(tickers)
    if not tickers:
        return {}
    yf = _yf()
    kwargs = {"start": start.isoformat()} if start else {"period": f"{years}y"}
    # threads=False: yfinance's threaded mode shares a sqlite tz-cache and
    # intermittently fails with "database is locked".
    raw = yf.download(
        tickers, interval="1d", auto_adjust=False, actions=False, group_by="ticker",
        threads=False, progress=False, **kwargs,
    )
    out: dict[str, pd.DataFrame] = {}
    for t in tickers:
        try:
            sub = raw[t] if isinstance(raw.columns, pd.MultiIndex) else raw
        except KeyError:
            sub = None
        out[t] = drop_phantom_bars(normalise(sub.dropna(how="all") if sub is not None else None))
    return out
