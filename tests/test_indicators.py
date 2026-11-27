"""Indicator tests. Three layers of evidence:

1. Published worked example: StockCharts ChartSchool's RSI spreadsheet (cs-rsi.xls).
2. Hand-worked fixtures, arithmetic in the comments, small enough to check on paper.
3. A frozen fixture produced by TA-Lib 0.8.3 (an independent C implementation) on
   300 real RELIANCE bars; see tests/fixtures/make_talib_fixture.py.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from pipeline import indicators as ind

FIXTURES = Path(__file__).parent / "fixtures"


def s(values, start="2026-01-05"):
    return pd.Series(values, index=pd.bdate_range(start, periods=len(values)), dtype="float64")


# =============================================================================
# RSI
# =============================================================================

# StockCharts ChartSchool "Relative Strength Index (RSI)" worked example. The page
# shows these closes rounded to 2dp; the spreadsheet computes on these 4dp values
# (with the 2dp closes every RSI comes out ~0.07 low, so the 4dp ones are the real input).
STOCKCHARTS_CLOSES = [
    44.3389, 44.0902, 44.1497, 43.6124, 44.3278, 44.8264, 45.0955, 45.4245, 45.8433,
    46.0826, 45.8931, 46.0328, 45.6140, 46.2820, 46.2820, 46.0028, 46.0328, 46.4116,
    46.2222, 45.6439, 46.2122, 46.2521, 45.7137, 46.4515, 45.7835, 45.3548, 44.0288,
    44.1783, 44.2181, 44.5672, 43.4205, 42.6628, 43.1314,
]
STOCKCHARTS_RSI_14 = [  # published, one per close from the 15th onward
    70.53, 66.32, 66.55, 69.41, 66.36, 57.97, 62.93, 63.26, 56.06, 62.38,
    54.71, 50.42, 39.99, 41.46, 41.87, 45.46, 37.30, 33.08, 37.77,
]


def test_rsi_matches_stockcharts_worked_example():
    r = ind.rsi(s(STOCKCHARTS_CLOSES), 14)
    assert r.iloc[:14].isna().all()  # needs 15 closes for the first value
    np.testing.assert_array_equal(r.iloc[14:].round(2).to_numpy(), STOCKCHARTS_RSI_14)


def test_rsi_seed_is_simple_average_of_first_period():
    # StockCharts: "First Average Gain = Sum of Gains over the past 14 periods / 14"
    # -> 0.2384 / 0.0996 (shown as 0.24 / 0.10). RS = 2.3936, RSI = 70.53.
    ch = np.diff(STOCKCHARTS_CLOSES[:15])
    ag, al = ch.clip(min=0).mean(), (-ch).clip(min=0).mean()
    assert round(ag, 4) == 0.2384 and round(al, 4) == 0.0996
    assert round(100 - 100 / (1 + ag / al), 2) == 70.53


def test_rsi_hand_worked_period_3():
    # closes   10   11  10.5  11.5   12    11
    # change        +1  -0.5   +1  +0.5    -1
    # seed @3: avg_gain = (1+0+1)/3 = 2/3, avg_loss = (0+.5+0)/3 = 1/6, RS = 4  -> RSI 80
    # @4 (+0.5): ag = (2/3*2 + .5)/3 = 11/18, al = (1/6*2 + 0)/3 = 2/18, RS = 5.5 -> 84.6154
    # @5 (-1):   ag = (11/18*2)/3 = 11/27,   al = (2/18*2 + 1)/3 = 11/27, RS = 1 -> 50
    r = ind.rsi(s([10, 11, 10.5, 11.5, 12, 11]), 3)
    assert r.iloc[:3].isna().all()
    assert r.iloc[3] == pytest.approx(80.0)
    assert r.iloc[4] == pytest.approx(100 - 100 / 6.5)  # 84.6154
    assert r.iloc[5] == pytest.approx(50.0)


def test_rsi_is_wilder_not_cutler():
    # Cutler's variant (SMA of the last 3 gains/losses) at the last bar of the fixture
    # above: gains .5+1+0... = (1 + .5 + 0)/3 vs losses (0 + 0 + 1)/3 -> RS 1.5 -> 60.
    # Wilder must give 50. Also not pandas' default EWM span (alpha = 2/(n+1)).
    closes = s([10, 11, 10.5, 11.5, 12, 11])
    assert ind.rsi(closes, 3).iloc[-1] == pytest.approx(50.0)
    ch = closes.diff()
    g, l = ch.clip(lower=0), (-ch).clip(lower=0)
    span_rsi = 100 - 100 / (1 + g.ewm(span=3, adjust=False).mean() / l.ewm(span=3, adjust=False).mean())
    assert abs(span_rsi.iloc[-1] - 50.0) > 1


def test_rsi_7_and_14_match_talib_on_real_data():
    f = pd.read_csv(FIXTURES / "talib_reliance.csv", index_col="Date", parse_dates=True)
    for p in (7, 14):
        mine, ref = ind.rsi(f["Close"], p), f[f"talib_rsi_{p}"]
        assert mine.isna().equals(ref.isna())
        np.testing.assert_allclose(mine.dropna(), ref.dropna(), atol=1e-8, rtol=0)


@pytest.mark.parametrize("closes,expected", [
    ([1, 2, 3, 4, 5, 6, 7, 8], 100.0),   # only gains
    ([8, 7, 6, 5, 4, 3, 2, 1], 0.0),     # only losses
    ([5] * 8, 50.0),                     # flat: defined as neutral
])
def test_rsi_extremes(closes, expected):
    assert ind.rsi(s(closes), 7).iloc[-1] == pytest.approx(expected)


def test_rsi_bounded_and_short_input():
    rng = np.random.default_rng(0)
    r = ind.rsi(s(100 + rng.normal(0, 1, 400).cumsum()), 14).dropna()
    assert ((r >= 0) & (r <= 100)).all()
    assert ind.rsi(s([1, 2, 3]), 14).isna().all()       # too short -> all NaN, no crash
    assert ind.rsi(s(list(range(15))), 14).notna().sum() == 1


def test_rsi_rejects_nan():
    with pytest.raises(ValueError):
        ind.rsi(s([1, 2, np.nan, 4, 5]), 2)


# =============================================================================
# Moving averages and % distance (dma_50, dma_200)
# =============================================================================

def test_pct_change_sign_and_value():
    assert ind.pct_change(110, 100) == pytest.approx(10.0)
    assert ind.pct_change(90, 100) == pytest.approx(-10.0)
    assert ind.pct_change(100, 0) != ind.pct_change(100, 0)  # NaN, not inf
    assert np.isnan(ind.pct_change(np.nan, 100))


def test_sma_hand_worked():
    # closes 1..10, window 3: first value at index 2 = (1+2+3)/3 = 2; last = (8+9+10)/3 = 9
    m = ind.sma(s(range(1, 11)), 3)
    assert m.iloc[:2].isna().all()
    assert m.iloc[2] == pytest.approx(2.0) and m.iloc[-1] == pytest.approx(9.0)


def test_pct_from_sma_above_and_below():
    # above: close 10 vs SMA3 (8+9+10)/3 = 9 -> +11.1111%
    assert ind.pct_from_sma(s(range(1, 11)), 3).iloc[-1] == pytest.approx(100 / 9)
    # below: closes 10,10,10,7 -> SMA4 = 9.25; (7 - 9.25) / 9.25 = -24.3243%
    assert ind.pct_from_sma(s([10, 10, 10, 7]), 4).iloc[-1] == pytest.approx(-2.25 / 9.25 * 100)


def test_dma_200_needs_200_bars_and_includes_today():
    closes = s(range(1, 201))  # 1..200
    m = ind.sma(closes, 200)
    assert m.iloc[:199].isna().all()
    assert m.iloc[-1] == pytest.approx(100.5)                         # mean(1..200)
    assert ind.pct_from_sma(closes, 200).iloc[-1] == pytest.approx((200 - 100.5) / 100.5 * 100)
    assert ind.sma(closes.iloc[:199], 200).isna().all()               # 199 bars: blank, not partial


def test_dma_50_200_match_talib_on_real_data():
    f = pd.read_csv(FIXTURES / "talib_reliance.csv", index_col="Date", parse_dates=True)
    for w in (50, 200):
        mine, ref = ind.sma(f["Close"], w), f[f"talib_sma_{w}"]
        assert mine.isna().equals(ref.isna())
        np.testing.assert_allclose(mine.dropna(), ref.dropna(), atol=1e-8, rtol=0)
    # and the distance on the last bar, from the frozen reference values
    last = f.iloc[-1]
    expected = (last.Close - last.talib_sma_200) / last.talib_sma_200 * 100
    assert ind.pct_from_sma(f["Close"], 200).iloc[-1] == pytest.approx(expected, abs=1e-9)


# =============================================================================
# ATR (Wilder)
# =============================================================================

def test_atr_hand_worked_period_3():
    #        H    L     C     TR
    # 0     10    8     9     -   (no previous close)
    # 1     11    9    10     max(2, |11-9|, |9-9|)      = 2
    # 2     12   10    11     max(2, |12-10|, |10-10|)   = 2
    # 3     11   10  10.5     max(1, |11-11|, |10-11|)   = 1   seed = (2+2+1)/3 = 5/3
    # 4     14   12    13     max(2, 3.5, 1.5)           = 3.5 -> (5/3*2 + 3.5)/3 = 41/18
    # 5      9    8   8.5     max(1, |9-13|, |8-13|)     = 5   -> (41/18*2 + 5)/3 = 86/27  (gap down)
    h, l, c = s([10, 11, 12, 11, 14, 9]), s([8, 9, 10, 10, 12, 8]), s([9, 10, 11, 10.5, 13, 8.5])
    np.testing.assert_allclose(ind.true_range(h, l, c).iloc[1:], [2, 2, 1, 3.5, 5])
    a = ind.atr(h, l, c, 3)
    assert a.iloc[:3].isna().all()
    np.testing.assert_allclose(a.iloc[3:], [5 / 3, 41 / 18, 86 / 27])


def test_atr_matches_talib_on_real_data():
    f = pd.read_csv(FIXTURES / "talib_reliance.csv", index_col="Date", parse_dates=True)
    mine, ref = ind.atr(f["High"], f["Low"], f["Close"], 14), f["talib_atr_14"]
    assert mine.isna().equals(ref.isna())
    np.testing.assert_allclose(mine.dropna(), ref.dropna(), atol=1e-8, rtol=0)


# =============================================================================
# 52-week high / low
# =============================================================================

def test_52w_high_low_window_and_full_year_requirement():
    idx = pd.bdate_range("2025-01-01", "2026-02-27")
    px = pd.Series(100.0, index=idx)
    px.loc["2025-02-03"] = 150.0   # spike
    px.loc["2025-06-02"] = 60.0    # trough
    hi, lo = ind.high_52w(px), ind.low_52w(px)
    # less than a year of history -> blank, not "high since listing"
    assert hi.loc[:"2025-12-30"].isna().all() and lo.loc[:"2025-12-30"].isna().all()
    assert hi.loc["2026-01-01"] == 150 and lo.loc["2026-01-01"] == 60
    # spike on 2025-02-03 is inside the trailing 365 days on 2026-02-02, out on 2026-02-03
    assert hi.loc["2026-02-02"] == 150
    assert hi.loc["2026-02-03"] == 100
    assert lo.loc["2026-02-27"] == 60


def test_52w_distances():
    # close 90, 52w high 120, low 60 -> -25% from high, +50% above low
    assert ind.pct_change(90, 120) == pytest.approx(-25.0)
    assert ind.pct_change(90, 60) == pytest.approx(50.0)


# =============================================================================
# Weekly change and volume
# =============================================================================

def test_week_change_normal_week():
    # Fri 2026-11-20 close 100; week of 23-27 Nov ends at 104.5 -> +4.5%, +4.5 pts
    idx = pd.bdate_range("2026-11-16", "2026-11-27")
    c = pd.Series([98, 99, 97, 101, 100, 101, 102, 103, 104, 104.5], index=idx, dtype=float)
    assert ind.week_change_pct(c).loc["2026-11-27"] == pytest.approx(4.5)
    assert ind.week_change_points(c).loc["2026-11-27"] == pytest.approx(4.5)


def test_week_change_holiday_friday_and_monday():
    # Prev week ends Thu (Fri holiday) at 200; this week has no Monday, ends Fri at 190 -> -5%
    idx = pd.DatetimeIndex(["2026-11-16", "2026-11-17", "2026-11-18", "2026-11-19",
                            "2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27"])
    c = pd.Series([210, 205, 202, 200, 195, 194, 192, 190], index=idx, dtype=float)
    w = ind.week_change_pct(c)
    assert list(w.index.strftime("%Y-%m-%d")) == ["2026-11-20", "2026-11-27"]  # labelled by Friday
    assert w.loc["2026-11-27"] == pytest.approx(-5.0)
    assert np.isnan(w.loc["2026-11-20"])  # no previous week


def test_weekly_volume_and_ratio_short_week():
    # 10 prior weeks of 5 sessions x 1,000 = 5,000/week (1,000/day).
    # This week: Fri holiday, 4 sessions x 1,500 = 6,000 total.
    # Ratio is per-session: 1,500 / 1,000 = 1.5 (a naive weekly-total ratio would say 1.2).
    prior = pd.bdate_range("2026-09-14", "2026-11-20")
    this = pd.bdate_range("2026-11-23", "2026-11-26")
    v = pd.concat([pd.Series(1000.0, index=prior), pd.Series(1500.0, index=this)])
    assert ind.weekly_volume(v).loc["2026-11-27"] == 6000
    r = ind.volume_vs_avg(v, 10)
    assert r.loc["2026-11-27"] == pytest.approx(1.5)
    assert r.loc[:"2026-11-20"].isna().all()  # fewer than 10 prior weeks


def test_volume_ratio_normal_week_equals_total_ratio():
    prior = pd.bdate_range("2026-09-14", "2026-11-20")
    v = pd.concat([pd.Series(1000.0, index=prior), pd.Series(800.0, index=pd.bdate_range("2026-11-23", periods=5))])
    assert ind.volume_vs_avg(v, 10).iloc[-1] == pytest.approx(4000 / 5000)
