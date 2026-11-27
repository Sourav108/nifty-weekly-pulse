"""Fetch + cache behaviour, against an in-memory fake source (no network)."""
from __future__ import annotations

import json
from datetime import datetime

import numpy as np
import pandas as pd
import pytest

from pipeline import fetch as F
from pipeline.cache import cache_path, merge, needs_rebuild, read_cache, write_cache
from pipeline.config import Instrument, Universe, load_universe
from pipeline.source import OHLCV_COLUMNS, normalise

IST = F.IST
# Friday 27 Nov 2026, 07:00 IST Saturday-equivalent "after the close" moment.
AFTER_CLOSE = datetime(2026, 11, 28, 7, 0, tzinfo=IST)


def bars(start: str, end: str, base: float = 100.0, drop: list[str] | None = None) -> pd.DataFrame:
    idx = pd.bdate_range(start, end, name="Date")
    if drop:
        idx = idx.drop(pd.DatetimeIndex(drop))
    close = base + np.arange(len(idx), dtype=float)
    return pd.DataFrame({"Open": close, "High": close + 1, "Low": close - 1,
                         "Close": close, "Volume": 1000.0}, index=idx)


class FakeSource:
    """Serves a fixed 'full history' per ticker; honours start dates like Yahoo."""

    def __init__(self, histories: dict[str, pd.DataFrame], flaky: dict[str, int] | None = None):
        self.h = histories
        self.flaky = dict(flaky or {})   # ticker -> number of initial calls that return empty
        self.calls: list[tuple[str, object]] = []

    def source_ticker(self, symbol):
        return f"{symbol}.NS"

    def _get(self, t, start):
        if self.flaky.get(t, 0) > 0:
            self.flaky[t] -= 1
            return normalise(None)
        df = self.h.get(t)
        if df is None:
            return normalise(None)
        return normalise(df if start is None else df[df.index >= pd.Timestamp(start)])

    def fetch_history(self, t, start=None, years=3):
        self.calls.append(("one", t, start))
        return self._get(t, start)

    def fetch_history_batch(self, tickers, start=None, years=3):
        self.calls.append(("batch", tuple(tickers), start))
        return {t: self._get(t, start) for t in tickers}


def universe(n: int) -> Universe:
    return Universe("Test", Instrument("NIFTY50", "Nifty 50", None, "^NSEI"),
                    [Instrument(f"S{i}", f"Stock {i}", "X") for i in range(n)])


def fetcher(u, src, tmp_path, now=AFTER_CLOSE, **kw):
    return F.Fetcher(u, tmp_path, source=src, now=now, sleep=lambda s: None, **kw)


def full_histories(u, end="2026-11-27", start="2023-11-27"):
    h = {"^NSEI": bars(start, end, 20000)}
    for inst in u.constituents:
        h[f"{inst.symbol}.NS"] = bars(start, end)
    return h


# ---------------------------------------------------------------------------

def test_cold_run_fetches_full_history_and_writes_report(tmp_path):
    u = universe(3)
    src = FakeSource(full_histories(u))
    report = fetcher(u, src, tmp_path).run()
    assert report.last_session == "2026-11-27"
    assert {o.status for o in report.symbols.values()} == {"created"}
    df = read_cache(cache_path(tmp_path, "S0"))
    assert list(df.columns) == OHLCV_COLUMNS
    assert df.index[-1] == pd.Timestamp("2026-11-27")
    # one batch call, no start date (= full history)
    assert [c for c in src.calls if c[0] == "batch"] == [("batch", ("S0.NS", "S1.NS", "S2.NS"), None)]
    path = F.write_report(report, tmp_path)
    assert json.loads(path.read_text())["counts"] == {"created": 3}


def test_warm_run_fetches_only_delta_with_overlap(tmp_path):
    u = universe(2)
    old = full_histories(u, end="2026-11-20")
    fetcher(u, FakeSource(old), tmp_path, now=datetime(2026, 11, 21, 7, tzinfo=IST)).run()

    src = FakeSource(full_histories(u))
    report = fetcher(u, src, tmp_path).run()
    assert {o.status for o in report.symbols.values()} == {"updated"}
    batch = [c for c in src.calls if c[0] == "batch"][0]
    # starts OVERLAP_BARS bars before the cached end (20 Nov is a Friday -> 16 Nov)
    assert batch[2] == pd.Timestamp("2026-11-16").date()
    df = read_cache(cache_path(tmp_path, "S1"))
    assert df.index.is_unique and df.index.is_monotonic_increasing
    assert df.index[-1] == pd.Timestamp("2026-11-27")
    assert len(df) == len(full_histories(u)["S1.NS"])


def test_rerun_with_nothing_new_is_a_noop(tmp_path):
    u = universe(2)
    fetcher(u, FakeSource(full_histories(u)), tmp_path).run()
    before = {p.name: p.read_text() for p in tmp_path.glob("*.csv")}
    src = FakeSource(full_histories(u))
    report = fetcher(u, src, tmp_path).run()
    assert {o.status for o in report.symbols.values()} == {"up_to_date"}
    assert not [c for c in src.calls if c[0] == "batch"]
    assert {p.name: p.read_text() for p in tmp_path.glob("*.csv")} == before


def test_holiday_short_week(tmp_path):
    # Friday 27 Nov is a holiday for everyone: latest session is Thursday.
    u = universe(2)
    h = {t: df.drop(pd.Timestamp("2026-11-27")) for t, df in full_histories(u).items()}
    report = fetcher(u, FakeSource(h), tmp_path).run()
    assert report.last_session == "2026-11-26"
    assert {o.status for o in report.symbols.values()} == {"created"}


def test_short_history_is_kept_not_dropped(tmp_path):
    u = universe(2)
    h = full_histories(u)
    h["S1.NS"] = bars("2026-10-01", "2026-11-27")  # ~40 bars, a recent listing
    report = fetcher(u, FakeSource(h), tmp_path).run()
    assert report.symbols["S1"].status == "created"
    assert report.symbols["S1"].bars < 200
    assert read_cache(cache_path(tmp_path, "S1")).shape[0] == report.symbols["S1"].bars


def test_missing_symbol_is_retried_individually_then_failed(tmp_path):
    u = universe(20)
    h = full_histories(u)
    del h["S3.NS"]
    src = FakeSource(h)
    report = fetcher(u, src, tmp_path).run()
    assert report.failed == ["S3"]
    assert sum(1 for c in src.calls if c[:2] == ("one", "S3.NS")) == F.RETRIES
    F.check_failures(report)  # 1/20 = 5% -> allowed


def test_flaky_symbol_recovers_on_retry(tmp_path):
    u = universe(3)
    src = FakeSource(full_histories(u), flaky={"S1.NS": 2})  # empty in batch + 1st retry
    report = fetcher(u, src, tmp_path).run()
    assert report.symbols["S1"].status == "created"


def test_more_than_ten_percent_failures_fails_loudly(tmp_path):
    u = universe(10)
    h = full_histories(u)
    del h["S0.NS"], h["S1.NS"]  # 20%
    report = fetcher(u, FakeSource(h), tmp_path).run()
    with pytest.raises(F.FetchFailed, match="2/10"):
        F.check_failures(report)


def test_exactly_ten_percent_is_tolerated(tmp_path):
    u = universe(10)
    h = full_histories(u)
    del h["S0.NS"]
    F.check_failures(fetcher(u, FakeSource(h), tmp_path).run())


def test_missing_benchmark_fails_loudly(tmp_path):
    u = universe(2)
    h = full_histories(u)
    del h["^NSEI"]
    with pytest.raises(F.FetchFailed, match="benchmark"):
        fetcher(u, FakeSource(h), tmp_path).run()


def test_split_in_overlap_triggers_full_rebuild(tmp_path):
    u = universe(1)
    fetcher(u, FakeSource(full_histories(u, end="2026-11-20")), tmp_path,
            now=datetime(2026, 11, 21, 7, tzinfo=IST)).run()
    h = full_histories(u)
    h["S0.NS"] = h["S0.NS"].copy()
    h["S0.NS"][["Open", "High", "Low", "Close"]] /= 2  # 1:2 split adjusts all history
    report = fetcher(u, FakeSource(h), tmp_path).run()
    assert report.symbols["S0"].status == "rebuilt"
    df = read_cache(cache_path(tmp_path, "S0"))
    pd.testing.assert_series_equal(df["Close"], normalise(h["S0.NS"])["Close"], check_freq=False)


def test_symbol_that_stops_trading_keeps_cache_and_is_stale(tmp_path):
    u = universe(2)
    fetcher(u, FakeSource(full_histories(u, end="2026-11-20")), tmp_path,
            now=datetime(2026, 11, 21, 7, tzinfo=IST)).run()
    h = full_histories(u)
    h["S1.NS"] = full_histories(u, end="2026-11-20")["S1.NS"]  # suspended this week
    report = fetcher(u, FakeSource(h), tmp_path).run()
    assert report.symbols["S1"].status == "stale"
    assert report.symbols["S1"].last == "2026-11-20"
    assert report.failed == []


def test_provisional_bar_dropped_during_session(tmp_path):
    u = universe(1)
    during = datetime(2026, 11, 27, 14, 0, tzinfo=IST)  # Friday, market open
    report = fetcher(u, FakeSource(full_histories(u)), tmp_path, now=during).run()
    assert report.last_session == "2026-11-26"
    assert read_cache(cache_path(tmp_path, "S0")).index[-1] == pd.Timestamp("2026-11-26")


def test_batches_respect_batch_size(tmp_path):
    u = universe(7)
    src = FakeSource(full_histories(u))
    fetcher(u, src, tmp_path, batch_size=3).run()
    assert [len(c[1]) for c in src.calls if c[0] == "batch"] == [3, 3, 1]


# --- cache primitives -------------------------------------------------------

def test_merge_fresh_bar_wins_on_overlap():
    cached = bars("2026-11-02", "2026-11-20")
    fresh = bars("2026-11-16", "2026-11-27", base=200)
    m = merge(cached, fresh)
    assert m.index.is_unique and m.loc["2026-11-16", "Close"] == 200
    assert m.loc["2026-11-13", "Close"] == cached.loc["2026-11-13", "Close"]


def test_needs_rebuild_tolerance():
    cached = bars("2026-11-02", "2026-11-20")
    tweak = cached.copy()
    tweak["Close"] *= 1.005  # provisional-bar revision, not a split
    assert not needs_rebuild(cached, tweak)
    tweak["Close"] *= 1.5
    assert needs_rebuild(cached, tweak)


def test_write_cache_reports_change_and_roundtrips(tmp_path):
    df = bars("2026-11-02", "2026-11-06")
    p = tmp_path / "X.csv"
    assert write_cache(p, df) is True
    assert write_cache(p, df) is False
    pd.testing.assert_frame_equal(read_cache(p), normalise(df), check_freq=False)


def test_cache_name_is_filesystem_safe():
    assert Instrument("M&M", "", None).cache_name == "M_M"
    assert Instrument("BAJAJ-AUTO", "", None).cache_name == "BAJAJ-AUTO"


def test_real_universe_file_loads():
    u = load_universe()
    assert len(u.constituents) >= 1
    assert all(i.symbol and i.name and i.sector for i in u.constituents)


def test_phantom_holiday_bars_are_dropped():
    from pipeline.source import drop_phantom_bars
    df = pd.DataFrame(
        {"Open": [1452.8, 1458.8, 1458.8, 25839.25], "High": [1460, 1458.8, 1480, 25909.15],
         "Low": [1440, 1458.8, 1455.1, 25565.9], "Close": [1458.8, 1458.8, 1457.9, 25607.2],
         "Volume": [8.3e6, 0, 1.7e7, 0]},  # last row: an index bar (volume always 0 on Yahoo)
        index=pd.DatetimeIndex(["2026-01-14", "2026-01-15", "2026-01-16", "2026-01-19"], name="Date"))
    out = drop_phantom_bars(df)
    assert list(out.index.strftime("%m-%d")) == ["01-14", "01-16", "01-19"]
