"""Biggest movers: top gainers / losers, 200 DMA crosses, and how they are rendered.

Everything here runs on hand-built closes with fixed dates. Never read data/latest.json
in this file: it changes every week, so any expected value would go out of date."""
from __future__ import annotations

from datetime import datetime

import numpy as np
import pandas as pd
import pytest

from pipeline import compute as C
from pipeline import indicators as ind
from pipeline import render as R
from pipeline import summary as S
from pipeline.cache import cache_path, read_cache, write_cache
from pipeline.config import Instrument, Universe
from pipeline.fetch import IST

NOW = datetime(2026, 11, 28, 7, 0, tzinfo=IST)
PREV, END = "2026-11-20", "2026-11-27"  # final sessions of W47 and W48 (both Fridays)


def closes(changes: dict[str, float], start="2025-11-03", end=END, drop=()) -> pd.Series:
    """100.00 every session except the dates given, so the 200 DMA stays within a few paise
    of 100 and a close of 90 or 110 is unambiguously below or above it."""
    idx = pd.bdate_range(start, end, name="Date").drop(pd.DatetimeIndex(list(drop)))
    s = pd.Series(100.0, index=idx)
    for d, v in changes.items():
        s.loc[d] = v
    return s


def snapshot(tmp_path, series: dict[str, pd.Series | None], **kw) -> dict:
    def bars(c):
        return pd.DataFrame({"Open": c, "High": c, "Low": c, "Close": c, "Volume": 1000.0})
    for sym, c in {"NIFTY50": closes({}), **series}.items():
        if c is not None:
            write_cache(cache_path(tmp_path, Instrument(sym, "", None).cache_name), bars(c))
    u = Universe("Test", Instrument("NIFTY50", "Nifty 50", None, "^NSEI"),
                 [Instrument(s, f"{s} Ltd", "X") for s in series])
    return C.build_snapshot(u, tmp_path, now=NOW, max_failure_ratio=1.0, **kw)


# --- crosses: the maths ---------------------------------------------------------

@pytest.mark.parametrize("changes,expected", [
    ({PREV: 90, END: 110}, 1),                                        # below -> above
    ({PREV: 110, END: 90}, -1),                                       # above -> below
    ({PREV: 110, END: 120}, 0),                                       # stays above
    ({PREV: 90, END: 80}, 0),                                         # stays below
    ({PREV: 110, "2026-11-25": 80, END: 110}, 0),                     # dips below midweek, recovers
    ({"2026-11-13": 90, PREV: 110, END: 111}, 0),                     # crossed the week before, not this one
])
def test_weekly_cross_compares_final_closes(changes, expected):
    assert ind.week_sma_cross(closes(changes), 200).loc[END] == expected


def test_cross_uses_each_weeks_own_average():
    # Window of 2, by hand. W47 ends 10, 12: SMA 11, close 12 -> above.
    # W48 ends 20, 14: SMA 17, close 14 -> below, though 14 is above last week's SMA of 11.
    c = pd.Series([10.0, 12.0, 20.0, 14.0],
                  index=pd.DatetimeIndex(["2026-11-19", PREV, "2026-11-26", END]))
    assert ind.week_sma_cross(c, 2).loc[END] == -1


def test_cross_needs_the_average_in_both_weeks():
    idx = pd.bdate_range(end=END, periods=205)                        # 200 sessions by PREV, 205 by END
    c = pd.Series(100.0, index=idx)
    c.loc[PREV], c.loc[END] = 90, 110
    assert ind.week_sma_cross(c, 200).loc[END] == 1
    assert np.isnan(ind.week_sma_cross(c.iloc[1:], 200).loc[END])      # 199 by PREV: unknown, not "no cross"


def test_cross_when_friday_is_a_holiday():
    c = closes({PREV: 90, "2026-11-26": 110}, drop=[END])
    assert ind.week_sma_cross(c, 200).loc[END] == 1                    # week still labelled by its Friday


# --- snapshot -------------------------------------------------------------------

def test_snapshot_lists_crosses_with_direction(tmp_path):
    snap = snapshot(tmp_path, {
        "DOWN": closes({PREV: 110, END: 90}),
        "UP1": closes({PREV: 95, END: 105}),
        "UP2": closes({PREV: 90, END: 120}),
        "FLAT": closes({PREV: 110, END: 112}),
        "NEW": closes({PREV: 90, END: 110}, start="2026-08-03"),       # no 200 DMA yet
        "STALE": closes({"2026-11-13": 90, PREV: 110}, end=PREV),      # crossed last week, no trade since
        "GONE": None,
    })
    assert [(x["symbol"], x["direction"]) for x in snap["dma_200_crosses"]] == [
        ("UP2", "above"), ("UP1", "above"), ("DOWN", "below")]         # furthest from the average first
    up2 = snap["dma_200_crosses"][0]
    assert up2["close"] == 120 and up2["dma_200"] == 100.05            # (198*100 + 90 + 120) / 200
    assert up2["pct_vs_dma_200"] == 19.94 and up2["week_change_pct"] == 33.33
    rows = {r["symbol"]: r["dma_200_cross"] for r in snap["constituents"]}
    assert rows == {"DOWN": "below", "UP1": "above", "UP2": "above", "FLAT": None,
                    "NEW": None, "STALE": None, "GONE": None}


def test_top_five_each_way_in_order(tmp_path):
    changes = {"A": 1, "B": 2, "C": 3, "D": 4, "E": 5, "F": 6, "T": 6,   # seven up, F and T tied
               "P": -1, "Q": -2, "Z": 0}
    snap = snapshot(tmp_path, {s: closes({END: 100 + pct}) for s, pct in changes.items()})
    assert [(m["symbol"], m["week_change_pct"]) for m in snap["top_gainers"]] == [
        ("F", 6), ("T", 6), ("E", 5), ("D", 4), ("C", 3)]              # ties in symbol order, sixth dropped
    assert [(m["symbol"], m["week_change_pct"]) for m in snap["top_losers"]] == [("Q", -2), ("P", -1)]


# --- output ---------------------------------------------------------------------

@pytest.fixture
def snap(tmp_path):
    return snapshot(tmp_path, {"M&M": closes({PREV: 90, END: 110}), "DOWN": closes({PREV: 110, END: 90})})


def test_page_section(snap):
    html = R.movers_block(snap)
    gain, lose, cross = html.split('<div class="mcol">')[1:]
    assert '<a href="/s/M%26M/">M&amp;M</a>' in gain and "+22.22%" in gain and "DOWN" not in gain
    assert '<a href="/s/DOWN/">DOWN</a>' in lose and "−18.18%" in lose and "M&amp;M" not in lose
    assert cross.index("↑ Above") < cross.index("↓ Below")
    assert R.movers_block(snap) in R.render_page(snap, [{**snap["week"], "file": ""}])
    assert "/s/DOWN/" not in R.movers_block(snap, stock_pages={"M&M"})  # no link without a page


def test_job_summary(snap):
    md = S.render_summary(snap)
    assert "Week **2026-W48** (23–27 Nov 2026, 5 sessions)" in md
    assert "| Top gainers | Week |\n|---|---:|\n| M&M | +22.22% |\n" in md
    assert "| Top losers | Week |\n|---|---:|\n| DOWN | −18.18% |\n" in md
    assert "- M&M crossed **above** (+10.00% vs 200 DMA)\n- DOWN crossed **below** (−10.00% vs 200 DMA)" in md


def test_quiet_week_says_so(tmp_path):
    snap = snapshot(tmp_path, {"A": closes({})})
    html, md = R.movers_block(snap), S.render_summary(snap)
    for text in ("No stock gained", "No stock fell", "No stock crossed"):
        assert text in html
    assert "**Top gainers:** none" in md and "**Crossed 200 DMA:** none" in md


# --- repeat runs ------------------------------------------------------------------

def test_late_index_volume_changes_nothing_published(tmp_path):
    """Yahoo fills in the index's volume hours after the close. The backup cron then sees a
    changed cache file; the snapshot must not change, or the Action would commit again."""
    cache, out = tmp_path / "cache", tmp_path / "data"
    first = snapshot(cache, {"A": closes({END: 110})})
    assert C.write_outputs(first, out)
    path = cache_path(cache, "NIFTY50")
    bench = read_cache(path)
    bench.loc[END, "Volume"] = 316500
    assert write_cache(path, bench)
    u = Universe("Test", Instrument("NIFTY50", "Nifty 50", None), [Instrument("A", "A Ltd", "X")])
    later = C.build_snapshot(u, cache, now=datetime(2026, 11, 28, 13, 0, tzinfo=IST))
    assert C.write_outputs(later, out) == []
