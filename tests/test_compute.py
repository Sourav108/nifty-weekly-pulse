"""Snapshot assembly: wiring, degraded rows, index-level aggregates, output files."""
from __future__ import annotations

import json
from datetime import date, datetime

import numpy as np
import pandas as pd
import pytest

from pipeline import compute as C
from pipeline import indicators as ind
from pipeline.cache import cache_path, write_cache
from pipeline.config import Instrument, Universe
from pipeline.fetch import IST

NOW = datetime(2026, 11, 28, 7, 0, tzinfo=IST)


def make_bars(start, end, drift=0.0, seed=0, drop=()):
    idx = pd.bdate_range(start, end, name="Date").drop(pd.DatetimeIndex(list(drop)))
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(drift, 0.01, len(idx))))
    return pd.DataFrame({"Open": close, "High": close * 1.01, "Low": close * 0.99,
                         "Close": close, "Volume": rng.integers(1e5, 2e5, len(idx)).astype(float)},
                        index=idx)


def setup_universe(tmp_path, specs: dict[str, tuple[str, pd.DataFrame | None]],
                   bench_end="2026-11-27", drop=()):
    insts = []
    for sym, (sector, df) in specs.items():
        insts.append(Instrument(sym, f"{sym} Ltd", sector))
        if df is not None:
            write_cache(cache_path(tmp_path, Instrument(sym, "", None).cache_name), df)
    bench = Instrument("NIFTY50", "Nifty 50", None, "^NSEI")
    write_cache(cache_path(tmp_path, "NIFTY50"), make_bars("2023-11-27", bench_end, seed=99, drop=drop))
    return Universe("Test", bench, insts)


FULL = ("2023-11-27", "2026-11-27")


def test_row_values_are_the_indicator_functions(tmp_path):
    df = make_bars(*FULL, seed=1)
    u = setup_universe(tmp_path, {"AAA": ("IT", df)})
    snap = C.build_snapshot(u, tmp_path, now=NOW)
    r = snap["constituents"][0]
    c = df["Close"]
    assert r["status"] == "ok" and r["bars"] == len(df)
    assert r["close"] == round(c.iloc[-1], 2)
    assert r["rsi_7"] == round(ind.rsi(c, 7).iloc[-1], 2)
    assert r["rsi_14"] == round(ind.rsi(c, 14).iloc[-1], 2)
    assert r["dma_200"] == round(ind.sma(c, 200).iloc[-1], 2)
    assert r["pct_vs_dma_200"] == round(ind.pct_change(c.iloc[-1], ind.sma(c, 200).iloc[-1]), 2)
    assert r["pct_vs_dma_50"] == round(ind.pct_change(c.iloc[-1], ind.sma(c, 50).iloc[-1]), 2)
    assert r["week_change_pct"] == round((c.iloc[-1] / c.loc["2026-11-20"] - 1) * 100, 2)
    assert r["high_52w"] == round(df["High"].loc["2025-11-28":].max(), 2)
    assert r["volume_week"] == int(df["Volume"].loc["2026-11-23":].sum())
    assert r["pct_from_high_52w"] <= 0 <= r["pct_from_low_52w"]


def test_insufficient_history_keeps_row_and_blanks_what_it_cannot_compute(tmp_path):
    u = setup_universe(tmp_path, {
        "OLD": ("IT", make_bars(*FULL, seed=1)),
        "NEW": ("IT", make_bars("2026-08-03", "2026-11-27", seed=2)),  # ~85 bars
    })
    snap = C.build_snapshot(u, tmp_path, now=NOW)
    new = next(r for r in snap["constituents"] if r["symbol"] == "NEW")
    assert new["status"] == "insufficient_history"
    assert snap["data_quality"]["insufficient_history"] == ["NEW"]
    for have in ("close", "week_change_pct", "rsi_7", "rsi_14", "dma_50", "pct_vs_dma_50",
                 "atr_14", "volume_week", "volume_vs_10w_avg"):
        assert new[have] is not None, have
    for blank in ("dma_200", "pct_vs_dma_200", "high_52w", "low_52w",
                  "pct_from_high_52w", "pct_from_low_52w"):
        assert new[blank] is None, blank
    assert snap["breadth"]["no_data"] == 0  # still counts in breadth


def test_very_new_listing_has_only_close_level_fields(tmp_path):
    u = setup_universe(tmp_path, {"IPO": ("X", make_bars("2026-11-25", "2026-11-27"))})
    r = C.build_snapshot(u, tmp_path, now=NOW, max_failure_ratio=1.0)["constituents"][0]
    assert r["status"] == "insufficient_history" and r["close"] is not None
    assert r["week_change_pct"] is None and r["rsi_7"] is None  # no previous week, < 8 bars


def test_missing_and_stale_symbols(tmp_path):
    u = setup_universe(tmp_path, {
        "OK": ("A", make_bars(*FULL, seed=1)),
        "GONE": ("A", None),                                         # no cache at all
        "SUSP": ("A", make_bars("2023-11-27", "2026-11-20", seed=3)),  # nothing this week
    })
    snap = C.build_snapshot(u, tmp_path, now=NOW, max_failure_ratio=1.0)
    rows = {r["symbol"]: r for r in snap["constituents"]}
    assert rows["GONE"]["status"] == "missing" and rows["GONE"]["close"] is None
    assert rows["SUSP"]["status"] == "stale" and rows["SUSP"]["last_date"] == "2026-11-20"
    assert rows["SUSP"]["close"] is not None and rows["SUSP"]["week_change_pct"] is None
    assert rows["SUSP"]["rsi_14"] is None  # no stale-dated readings mixed into this week
    assert snap["breadth"]["no_data"] == 2
    assert [r["symbol"] for r in snap["constituents"]] == ["OK", "GONE", "SUSP"]  # universe order


def test_too_many_symbols_without_data_fails(tmp_path):
    specs = {f"S{i}": ("A", make_bars(*FULL, seed=i)) for i in range(8)}
    specs["X1"] = ("A", None)
    specs["X2"] = ("A", None)  # 2/10 = 20%
    u = setup_universe(tmp_path, specs)
    with pytest.raises(C.ComputeFailed, match="2/10"):
        C.build_snapshot(u, tmp_path, now=NOW)


def test_week_metadata_with_holiday(tmp_path):
    # Tue 24 Nov 2026 is a market holiday: no bar for anyone.
    hol = ["2026-11-24"]
    u = setup_universe(tmp_path, {"A": ("X", make_bars(*FULL, seed=1, drop=hol))}, drop=hol)
    w = C.build_snapshot(u, tmp_path, now=NOW)["week"]
    assert w == {"id": "2026-W48", "iso_year": 2026, "number": 48, "start": "2026-11-23",
                 "end": "2026-11-27", "sessions": 4, "prev_week_end": "2026-11-20"}
    closes = C.build_snapshot(u, tmp_path, now=NOW)["benchmark"]["week_closes"]
    assert [c["date"] for c in closes] == ["2026-11-20", "2026-11-23", "2026-11-25", "2026-11-26", "2026-11-27"]


def test_holiday_friday_week_ends_thursday(tmp_path):
    hol = ["2026-11-27"]
    u = setup_universe(tmp_path, {"A": ("X", make_bars(*FULL, seed=1, drop=hol))}, drop=hol)
    snap = C.build_snapshot(u, tmp_path, now=NOW)
    assert snap["as_of"] == "2026-11-26" and snap["week"]["id"] == "2026-W48"
    assert snap["constituents"][0]["week_change_pct"] is not None


def test_as_of_builds_a_past_week(tmp_path):
    u = setup_universe(tmp_path, {"A": ("X", make_bars(*FULL, seed=1))})
    snap = C.build_snapshot(u, tmp_path, as_of=date(2026, 10, 14), now=NOW)  # a Wednesday
    assert snap["week"]["id"] == "2026-W42" and snap["as_of"] == "2026-10-14"
    assert snap["week"]["sessions"] == 3  # Mon..Wed so far


def test_benchmark_breadth_sectors_movers(tmp_path):
    # Hand-built: set each stock's last-week and this-week closes exactly.
    def two_weeks(prev, now_):
        df = make_bars(*FULL, seed=7)
        df.loc["2026-11-20", "Close"] = prev
        df.loc["2026-11-27", "Close"] = now_
        return df
    u = setup_universe(tmp_path, {
        "IT1": ("IT", two_weeks(100, 110)),    # +10
        "IT2": ("IT", two_weeks(100, 104)),    # +4      IT mean = +7
        "BK1": ("Bank", two_weeks(100, 98)),   # -2
        "BK2": ("Bank", two_weeks(100, 94)),   # -6      Bank mean = -4
        "FL1": ("Flat", two_weeks(100, 100)),  # 0
        "FL2": ("Flat", two_weeks(100, 100.004)),  # +0.004 -> rounds to 0.00: unchanged
    })
    snap = C.build_snapshot(u, tmp_path, now=NOW)
    assert snap["breadth"] == {"advances": 2, "declines": 2, "unchanged": 2, "no_data": 0}
    assert [(s["sector"], s["mean_week_change_pct"], s["count"]) for s in snap["sectors"]] == [
        ("IT", 7.0, 2), ("Flat", 0.0, 2), ("Bank", -4.0, 2)]
    assert [g["symbol"] for g in snap["top_gainers"]] == ["IT1", "IT2"]  # only positive movers
    assert [g["symbol"] for g in snap["top_losers"]] == ["BK2", "BK1"]
    b = snap["benchmark"]
    assert b["week_change_pts"] == pytest.approx(b["close"] - b["prev_week_close"], abs=0.011)


def test_top_movers_capped_at_five(tmp_path):
    specs = {f"S{i}": ("X", make_bars(*FULL, seed=i)) for i in range(20)}
    snap = C.build_snapshot(setup_universe(tmp_path, specs), tmp_path, now=NOW)
    assert len(snap["top_gainers"]) <= 5 and len(snap["top_losers"]) <= 5
    pcts = [g["week_change_pct"] for g in snap["top_gainers"]]
    assert pcts == sorted(pcts, reverse=True)


def test_json_has_no_nan(tmp_path):
    u = setup_universe(tmp_path, {"NEW": ("X", make_bars("2026-11-02", "2026-11-27"))})
    snap = C.build_snapshot(u, tmp_path, now=NOW, max_failure_ratio=1.0)
    json.dumps(snap, allow_nan=False)  # raises on NaN / inf


def test_outputs_idempotent_and_latest_tracks_newest(tmp_path):
    u = setup_universe(tmp_path / "cache", {"A": ("X", make_bars(*FULL, seed=1))})
    out = tmp_path / "data"
    newest = C.build_snapshot(u, tmp_path / "cache", now=NOW)
    changed = C.write_outputs(newest, out)
    assert {p.name for p in changed} == {"2026-W48.json", "index.json", "latest.json"}

    # Same data, later generated_at: nothing rewritten.
    later = C.build_snapshot(u, tmp_path / "cache", now=datetime(2026, 11, 29, tzinfo=IST))
    assert C.write_outputs(later, out) == []

    # Backfilling an older week must not touch latest.json.
    older = C.build_snapshot(u, tmp_path / "cache", as_of=date(2026, 11, 13), now=NOW)
    changed = {p.name for p in C.write_outputs(older, out)}
    assert changed == {"2026-W46.json", "index.json"}
    idx = json.loads((out / "weekly" / "index.json").read_text())
    assert [w["id"] for w in idx["weeks"]] == ["2026-W48", "2026-W46"]
    assert json.loads((out / "latest.json").read_text())["week"]["id"] == "2026-W48"


# --- per-symbol series (stock pages) ------------------------------------------

def test_symbol_series_matches_indicators_and_cache(tmp_path):
    df = make_bars(*FULL, seed=5, drop=["2026-11-24"])
    as_of = pd.Timestamp("2026-11-27")
    s = C.symbol_series(df, as_of)
    keep = df.loc[:as_of]
    keep = keep[keep.index > as_of - pd.DateOffset(years=3)]
    # dates round-trip through the delta encoding
    dates = [pd.Timestamp(s["first_date"])]
    for d in s["date_deltas"]:
        dates.append(dates[-1] + pd.Timedelta(days=d))
    assert pd.DatetimeIndex(dates).equals(keep.index)
    assert 3 in s["date_deltas"] and 2 in s["date_deltas"]          # weekend, and the 24 Nov holiday
    assert s["close"] == [round(v, 2) for v in keep["Close"]]
    assert s["volume"] == [int(round(v)) for v in keep["Volume"]]
    # indicators come from the full history, then are sliced; leading NaNs become an offset
    full = df["Close"].loc[:as_of]
    for key, series, nd in (("dma_50", ind.sma(full, 50), 2), ("dma_200", ind.sma(full, 200), 2),
                            ("rsi_14", ind.rsi(full, 14), 1)):
        sliced = series[keep.index]
        start = s[key]["start"]
        assert sliced.iloc[:start].isna().all() and sliced.iloc[start:].notna().all()
        assert s[key]["values"] == [round(v, nd) for v in sliced.iloc[start:]]
        assert start + len(s[key]["values"]) == len(s["close"])


def test_symbol_series_respects_as_of_and_short_history():
    df = make_bars("2026-08-03", "2026-11-27", seed=2)
    s = C.symbol_series(df, pd.Timestamp("2026-11-20"))
    assert len(s["close"]) == len(df.loc[:"2026-11-20"])
    assert s["dma_200"]["values"] == [] and s["dma_200"]["start"] == len(s["close"])
    assert C.symbol_series(df.iloc[0:0], pd.Timestamp("2026-11-20")) is None


def test_write_symbol_series_files_idempotent_and_pruned(tmp_path):
    u = setup_universe(tmp_path / "cache", {"A": ("X", make_bars(*FULL, seed=1)),
                                            "M&M": ("X", make_bars(*FULL, seed=2)), "GONE": ("X", None)})
    out = tmp_path / "data"
    changed = C.write_symbol_series(u, tmp_path / "cache", out)
    assert sorted(p.name for p in changed) == ["A.json", "M_M.json"]   # no file for a symbol without data
    assert C.write_symbol_series(u, tmp_path / "cache", out) == []      # unchanged -> nothing written
    (out / "symbols" / "OLD.json").write_text("{}")                      # left the universe
    assert [p.name for p in C.write_symbol_series(u, tmp_path / "cache", out)] == ["OLD.json"]
    assert not (out / "symbols" / "OLD.json").exists()
    doc = json.loads((out / "symbols" / "M_M.json").read_text())
    assert doc["symbol"] == "M&M" and doc["as_of"] == "2026-11-27"
