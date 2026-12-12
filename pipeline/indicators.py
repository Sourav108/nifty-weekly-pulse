"""Indicators: pure functions over pandas Series. No I/O, no global state.

Every function returns NaN wherever its own look-back isn't satisfied, never a
partial-window value. That is what makes a short-history symbol degrade
field by field instead of crashing or showing a misleading number.

Daily series are indexed by a DatetimeIndex of trading sessions (one row per
session, ascending, no NaN closes: the cache guarantees this).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

TRADING_DAYS_52W = pd.Timedelta(days=365)
WEEK_RULE = "W-FRI"  # NSE week: Mon..Fri, labelled by its Friday (even if Friday was a holiday)


def _require_clean(s: pd.Series, name: str) -> np.ndarray:
    a = s.to_numpy(dtype="float64")
    if np.isnan(a).any():
        raise ValueError(f"{name} contains NaN; indicators expect a gap-free session series")
    return a


# --- percentages ---------------------------------------------------------

def pct_change(value, reference):
    """(value - reference) / reference * 100. Works on scalars or aligned Series.
    Positive = value above reference. Returns NaN if reference is 0 or NaN."""
    if isinstance(value, pd.Series) or isinstance(reference, pd.Series):
        ref = reference.where(reference != 0) if isinstance(reference, pd.Series) else (
            np.nan if reference == 0 else reference)
        return (value - ref) / ref * 100.0
    if reference is None or value is None or reference == 0 or np.isnan(reference) or np.isnan(value):
        return np.nan
    return (value - reference) / reference * 100.0


# --- moving averages -----------------------------------------------------

def sma(close: pd.Series, window: int) -> pd.Series:
    """Simple moving average of the last `window` sessions, inclusive of today.
    NaN until `window` sessions exist. Used for dma_50 / dma_200."""
    return close.astype("float64").rolling(window, min_periods=window).mean()


def pct_from_sma(close: pd.Series, window: int) -> pd.Series:
    """% distance of close above (+) / below (-) its `window`-session SMA."""
    return pct_change(close.astype("float64"), sma(close, window))


# --- RSI (Wilder) --------------------------------------------------------

def _rsi_from_avgs(avg_gain: float, avg_loss: float) -> float:
    if avg_loss == 0.0:
        return 100.0 if avg_gain > 0.0 else 50.0  # flat window: neither overbought nor oversold
    return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)


def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """Wilder's RSI.

    1. change_t = close_t - close_{t-1}; gain = max(change, 0); loss = max(-change, 0).
    2. Seed: first avg_gain / avg_loss = simple mean of the first `period` gains / losses.
    3. Then Wilder smoothing (an EMA with alpha = 1/period, NOT 2/(period+1)):
         avg_t = (avg_{t-1} * (period - 1) + x_t) / period
    4. RSI = 100 - 100 / (1 + avg_gain / avg_loss).

    The first value lands on the bar at position `period` (it needs period+1
    closes); earlier bars are NaN. This is the definition StockCharts and TA-Lib
    use; see tests/test_indicators.py for the reference checks.
    """
    if period < 1:
        raise ValueError("period must be >= 1")
    c = _require_clean(close, "close")
    out = np.full(len(c), np.nan)
    if len(c) <= period:
        return pd.Series(out, index=close.index, name=f"rsi_{period}")
    change = np.diff(c)
    gain = np.where(change > 0, change, 0.0)
    loss = np.where(change < 0, -change, 0.0)
    avg_gain = gain[:period].mean()
    avg_loss = loss[:period].mean()
    out[period] = _rsi_from_avgs(avg_gain, avg_loss)
    for i in range(period, len(change)):
        avg_gain = (avg_gain * (period - 1) + gain[i]) / period
        avg_loss = (avg_loss * (period - 1) + loss[i]) / period
        out[i + 1] = _rsi_from_avgs(avg_gain, avg_loss)
    return pd.Series(out, index=close.index, name=f"rsi_{period}")


# --- ATR (Wilder) --------------------------------------------------------

def true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    """max(H-L, |H-C_prev|, |L-C_prev|). NaN on the first bar (no previous close)."""
    prev = close.astype("float64").shift(1)
    tr = pd.concat([high - low, (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
    tr[prev.isna()] = np.nan
    return tr


def atr(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    """Wilder's Average True Range.

    Seed = mean of the first `period` true ranges (bars 1..period; bar 0 has no
    previous close), then avg_t = (avg_{t-1} * (period-1) + TR_t) / period.
    First value at position `period`. Matches TA-Lib's ATR exactly. (StockCharts
    instead counts H-L of bar 0 as a TR; the seed difference decays by
    (13/14)^n and is < 0.1% after ~95 bars.)
    """
    _require_clean(close, "close")
    tr = true_range(high, low, close).to_numpy()
    out = np.full(len(tr), np.nan)
    if len(tr) <= period:
        return pd.Series(out, index=close.index, name=f"atr_{period}")
    avg = tr[1:period + 1].mean()
    out[period] = avg
    for i in range(period + 1, len(tr)):
        avg = (avg * (period - 1) + tr[i]) / period
        out[i] = avg
    return pd.Series(out, index=close.index, name=f"atr_{period}")


# --- 52-week range -------------------------------------------------------

def _rolling_52w(s: pd.Series, how: str) -> pd.Series:
    roll = s.astype("float64").rolling(TRADING_DAYS_52W, min_periods=1)
    out = roll.max() if how == "max" else roll.min()
    # Only valid once a full 52 weeks of history exists; otherwise it would be a
    # "since listing" figure masquerading as a 52-week one.
    if s.empty:
        return out
    have_full_year = s.index >= s.index[0] + TRADING_DAYS_52W - pd.Timedelta(days=1)
    return out.where(have_full_year)


def high_52w(high: pd.Series) -> pd.Series:
    """Highest value in the trailing 365 calendar days (inclusive of today).
    Pass intraday highs to match what NSE/brokers publish; pass closes for a close-only read."""
    return _rolling_52w(high, "max").rename("high_52w")


def low_52w(low: pd.Series) -> pd.Series:
    """Lowest value in the trailing 365 calendar days (inclusive of today)."""
    return _rolling_52w(low, "min").rename("low_52w")


# --- weekly aggregates ---------------------------------------------------

def weekly_close(close: pd.Series) -> pd.Series:
    """Last close of each Mon-Fri week, labelled by that week's Friday.
    A holiday Friday just means the week's last session was Thursday."""
    return close.astype("float64").resample(WEEK_RULE).last().dropna()


def week_change_pct(close: pd.Series) -> pd.Series:
    """Per week: % change of the week's final close vs the previous week's final close."""
    w = weekly_close(close)
    return pct_change(w, w.shift(1)).rename("week_change_pct")


def week_change_points(close: pd.Series) -> pd.Series:
    w = weekly_close(close)
    return (w - w.shift(1)).rename("week_change_pts")


def week_sma_cross(close: pd.Series, window: int) -> pd.Series:
    """Per week: +1 if the close crossed above its `window`-session SMA, -1 if below, 0 if neither.

    Compares the week's final close with the SMA on that day, against the same
    reading at the previous week's final close. A cross that reverses within the
    week is therefore 0. NaN until both weeks have an SMA."""
    gap = weekly_close(close.astype("float64") - sma(close, window))
    gap = gap.reindex(weekly_close(close).index)
    prev = gap.shift(1)
    out = pd.Series(0.0, index=gap.index, name=f"week_sma_{window}_cross")
    out[(prev <= 0) & (gap > 0)] = 1.0
    out[(prev >= 0) & (gap < 0)] = -1.0
    return out.where(gap.notna() & prev.notna())


def weekly_volume(volume: pd.Series) -> pd.Series:
    """Total volume traded per week."""
    v = volume.astype("float64")
    sessions = v.resample(WEEK_RULE).count()
    return v.resample(WEEK_RULE).sum()[sessions > 0].rename("volume_week")


def volume_vs_avg(volume: pd.Series, weeks: int = 10) -> pd.Series:
    """Per week: this week's average daily volume / average daily volume over the
    previous `weeks` weeks (excluding this one).

    Using per-session averages rather than weekly totals keeps a 4-day holiday
    week from reading as artificially quiet; in a normal 5-day week it equals
    volume_week / mean(previous 10 weekly totals). NaN until `weeks` prior weeks exist.
    """
    v = volume.astype("float64")
    total = v.resample(WEEK_RULE).sum()
    sessions = v.resample(WEEK_RULE).count()
    keep = sessions > 0
    total, sessions = total[keep], sessions[keep]
    this_week = total / sessions
    prior = total.shift(1).rolling(weeks, min_periods=weeks).sum() / \
        sessions.shift(1).rolling(weeks, min_periods=weeks).sum()
    return (this_week / prior.where(prior > 0)).rename(f"volume_vs_{weeks}w_avg")
