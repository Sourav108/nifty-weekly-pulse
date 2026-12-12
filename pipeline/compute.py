"""Stage 2: cached bars -> weekly snapshot JSON.

    python -m pipeline.compute                    # snapshot for the latest session
    python -m pipeline.compute --as-of 2026-10-17 # snapshot for the week containing that date
    python -m pipeline.compute --backfill 26      # the last 26 weeks (for the week picker)

Writes data/weekly/<YYYY>-W<ww>.json, data/weekly/index.json and data/latest.json
(a copy of the newest week). A file is only rewritten when its content apart
from `generated_at` changed, so re-running on unchanged data produces no diff.

All indicator maths lives in pipeline/indicators.py; this module only slices
series to the snapshot date, picks values and assembles the document.
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from . import indicators as ind
from .cache import cache_path, read_cache
from .config import CACHE_DIR, DATA_DIR, MAX_FAILURE_RATIO, UNIVERSE_PATH, Instrument, Universe, load_universe
from .fetch import IST

log = logging.getLogger("pipeline.compute")

SCHEMA_VERSION = 1
MIN_BARS_FULL = 200   # below this a symbol is `insufficient_history`
TOP_N = 5

# Decimal places per output field (None = integer).
ROUNDING: dict[str, int | None] = {
    "close": 2, "prev_week_close": 2, "week_change_pct": 2, "week_change_pts": 2,
    "rsi_7": 2, "rsi_14": 2,
    "dma_50": 2, "dma_200": 2, "pct_vs_dma_50": 2, "pct_vs_dma_200": 2,
    "high_52w": 2, "low_52w": 2, "pct_from_high_52w": 2, "pct_from_low_52w": 2,
    "volume_week": None, "volume_vs_10w_avg": 2,
    "atr_14": 2, "atr_14_pct": 2,
}
INDICATOR_FIELDS = list(ROUNDING)
CROSS = {1.0: "above", -1.0: "below"}  # side of the 200 DMA the stock moved to


class ComputeFailed(RuntimeError):
    pass


def _clean(v: Any, field: str | None = None) -> Any:
    """NaN -> None, numpy -> python, apply per-field rounding."""
    if v is None:
        return None
    if isinstance(v, (float, int)) or hasattr(v, "item"):
        v = float(v)
        if math.isnan(v) or math.isinf(v):
            return None
        nd = ROUNDING.get(field, 4) if field else 4
        return int(round(v)) if nd is None else round(v, nd)
    return v


def _at(series: pd.Series, key) -> float:
    try:
        return float(series.loc[key])
    except KeyError:
        return math.nan


def week_label(ts: pd.Timestamp) -> pd.Timestamp:
    """Friday that labels the Mon-Fri week containing ts."""
    return ts.to_period(ind.WEEK_RULE).end_time.normalize()


# --------------------------------------------------------------------------

def symbol_row(inst: Instrument, bars: pd.DataFrame, as_of: pd.Timestamp,
               wk: pd.Timestamp) -> dict[str, Any]:
    row: dict[str, Any] = {"symbol": inst.symbol, "name": inst.name, "sector": inst.sector}
    df = bars.loc[:as_of]
    blank = {**{f: None for f in INDICATOR_FIELDS}, "dma_200_cross": None}
    if df.empty:
        return {**row, "status": "missing", "bars": 0, "last_date": None, **blank}

    c, last = df["Close"], df.index[-1]
    row.update(bars=len(df), last_date=last.strftime("%Y-%m-%d"))
    if week_label(last) != wk:
        # No session this week (suspension / data gap): don't mix in stale-dated readings.
        return {**row, "status": "stale", **blank, "close": _clean(c.iloc[-1], "close")}

    close = float(c.iloc[-1])
    dma50, dma200 = ind.sma(c, 50).iloc[-1], ind.sma(c, 200).iloc[-1]
    hi, lo = ind.high_52w(df["High"]).iloc[-1], ind.low_52w(df["Low"]).iloc[-1]
    atr14 = ind.atr(df["High"], df["Low"], c, 14).iloc[-1]
    weekly = ind.weekly_close(c)
    values = {
        "close": close,
        "prev_week_close": _at(weekly.shift(1), wk),
        "week_change_pct": _at(ind.week_change_pct(c), wk),
        "week_change_pts": _at(ind.week_change_points(c), wk),
        "rsi_7": ind.rsi(c, 7).iloc[-1],
        "rsi_14": ind.rsi(c, 14).iloc[-1],
        "dma_50": dma50, "pct_vs_dma_50": ind.pct_change(close, dma50),
        "dma_200": dma200, "pct_vs_dma_200": ind.pct_change(close, dma200),
        "high_52w": hi, "pct_from_high_52w": ind.pct_change(close, hi),
        "low_52w": lo, "pct_from_low_52w": ind.pct_change(close, lo),
        "volume_week": _at(ind.weekly_volume(df["Volume"]), wk),
        "volume_vs_10w_avg": _at(ind.volume_vs_avg(df["Volume"], 10), wk),
        "atr_14": atr14, "atr_14_pct": atr14 / close * 100,  # ATR as % of price: comparable across stocks
    }
    row["status"] = "insufficient_history" if len(df) < MIN_BARS_FULL else "ok"
    row.update({f: _clean(values[f], f) for f in INDICATOR_FIELDS})
    row["dma_200_cross"] = CROSS.get(_at(ind.week_sma_cross(c, 200), wk))
    return row


def breadth(rows: list[dict]) -> dict[str, int]:
    """Advance/decline on the 2dp-rounded weekly % change (as displayed)."""
    out = {"advances": 0, "declines": 0, "unchanged": 0, "no_data": 0}
    for r in rows:
        v = r["week_change_pct"]
        key = "no_data" if v is None else "advances" if v > 0 else "declines" if v < 0 else "unchanged"
        out[key] += 1
    return out


def sector_performance(rows: list[dict]) -> list[dict]:
    """Equal-weighted mean weekly % change per sector, best first."""
    df = pd.DataFrame([r for r in rows if r["week_change_pct"] is not None])
    if df.empty:
        return []
    g = df.groupby("sector")["week_change_pct"]
    out = [{"sector": sec, "mean_week_change_pct": _clean(vals.mean(), "week_change_pct"),
            "count": int(vals.size), "advances": int((vals > 0).sum()), "declines": int((vals < 0).sum())}
           for sec, vals in g]
    return sorted(out, key=lambda x: (-x["mean_week_change_pct"], x["sector"]))


def movers(rows: list[dict], n: int = TOP_N) -> tuple[list[dict], list[dict]]:
    have = [r for r in rows if r["week_change_pct"] is not None]
    keep = ("symbol", "name", "sector", "close", "week_change_pct")
    slim = lambda r: {k: r[k] for k in keep}
    gainers = sorted(have, key=lambda r: (-r["week_change_pct"], r["symbol"]))[:n]
    losers = sorted(have, key=lambda r: (r["week_change_pct"], r["symbol"]))[:n]
    return [slim(r) for r in gainers if r["week_change_pct"] > 0], \
           [slim(r) for r in losers if r["week_change_pct"] < 0]


def dma_200_crosses(rows: list[dict]) -> list[dict]:
    """Stocks that ended the week on the other side of their 200 DMA: moves above
    first, then below, each with the stock furthest from its average first."""
    keep = ("symbol", "name", "sector", "close", "week_change_pct", "dma_200", "pct_vs_dma_200")
    crossed = sorted((r for r in rows if r["dma_200_cross"]),
                     key=lambda r: (r["dma_200_cross"], -abs(r["pct_vs_dma_200"]), r["symbol"]))
    return [{**{k: r[k] for k in keep}, "direction": r["dma_200_cross"]} for r in crossed]


def build_snapshot(u: Universe, cache_dir: Path = CACHE_DIR, as_of: date | None = None,
                   now: datetime | None = None,
                   max_failure_ratio: float = MAX_FAILURE_RATIO) -> dict[str, Any]:
    bench = read_cache(cache_path(cache_dir, u.benchmark.cache_name))
    if as_of is not None:
        bench = bench.loc[:pd.Timestamp(as_of)]
    if bench.empty:
        raise ComputeFailed(f"no benchmark ({u.benchmark.symbol}) data on or before {as_of or 'today'}")

    as_of_ts = bench.index[-1]
    wk = week_label(as_of_ts)
    sessions = bench.index[(bench.index > wk - pd.Timedelta(days=7)) & (bench.index <= as_of_ts)]
    iso = as_of_ts.isocalendar()
    bc = bench["Close"]
    b_weekly = ind.weekly_close(bc)
    prev_week_end = b_weekly.index[b_weekly.index < wk]

    rows = [symbol_row(i, read_cache(cache_path(cache_dir, i.cache_name)), as_of_ts, wk)
            for i in u.constituents]

    br = breadth(rows)
    if br["no_data"] / len(rows) > max_failure_ratio:
        bad = [r["symbol"] for r in rows if r["week_change_pct"] is None]
        raise ComputeFailed(f"{br['no_data']}/{len(rows)} symbols have no weekly change "
                            f"(> {max_failure_ratio:.0%}): {', '.join(bad[:20])}")
    gainers, losers = movers(rows)

    return {
        "schema_version": SCHEMA_VERSION,
        "universe": u.name,
        "week": {
            "id": f"{iso.year}-W{iso.week:02d}",
            "iso_year": int(iso.year), "number": int(iso.week),
            "start": sessions[0].strftime("%Y-%m-%d"),
            "end": as_of_ts.strftime("%Y-%m-%d"),
            "sessions": int(len(sessions)),
            "prev_week_end": prev_week_end[-1].strftime("%Y-%m-%d") if len(prev_week_end) else None,
        },
        "as_of": as_of_ts.strftime("%Y-%m-%d"),
        "generated_at": (now or datetime.now(IST)).astimezone(IST).isoformat(timespec="seconds"),
        "benchmark": {
            "symbol": u.benchmark.symbol, "name": u.benchmark.name,
            "close": _clean(bc.iloc[-1], "close"),
            "prev_week_close": _clean(_at(b_weekly.shift(1), wk), "close"),
            "week_change_pts": _clean(_at(ind.week_change_points(bc), wk), "week_change_pts"),
            "week_change_pct": _clean(_at(ind.week_change_pct(bc), wk), "week_change_pct"),
            # previous week's final close, then each session this week (for the sparkline)
            "week_closes": [
                {"date": d.strftime("%Y-%m-%d"), "close": _clean(v, "close")}
                for d, v in bc.loc[prev_week_end[-1] if len(prev_week_end) else sessions[0]:as_of_ts].items()
            ],
        },
        "breadth": br,
        "sectors": sector_performance(rows),
        "top_gainers": gainers,
        "top_losers": losers,
        "dma_200_crosses": dma_200_crosses(rows),
        "data_quality": {
            s: [r["symbol"] for r in rows if r["status"] == s]
            for s in ("insufficient_history", "stale", "missing")
        },
        "constituents": rows,
    }


# --- output ------------------------------------------------------------------

def _dump(doc: dict) -> str:
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


def _write_if_changed(path: Path, doc: dict) -> bool:
    """Write unless the file already holds the same document apart from generated_at."""
    if path.exists():
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
            if {**old, "generated_at": None} == {**doc, "generated_at": None}:
                return False
        except json.JSONDecodeError:
            pass
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(_dump(doc), encoding="utf-8")
    tmp.replace(path)
    return True


def write_outputs(snap: dict, data_dir: Path = DATA_DIR) -> list[Path]:
    """Write the weekly file, refresh the week index, and latest.json if this is the newest week."""
    weekly_dir = Path(data_dir) / "weekly"
    changed: list[Path] = []
    p = weekly_dir / f"{snap['week']['id']}.json"
    if _write_if_changed(p, snap):
        changed.append(p)

    weeks = []
    for f in sorted(weekly_dir.glob("*-W*.json")):
        w = json.loads(f.read_text(encoding="utf-8"))
        weeks.append({"id": w["week"]["id"], "start": w["week"]["start"], "end": w["week"]["end"],
                      "file": f"weekly/{f.name}"})
    weeks.sort(key=lambda w: w["end"], reverse=True)
    idx = weekly_dir / "index.json"
    idx_text = json.dumps({"weeks": weeks}, indent=2) + "\n"
    if not idx.exists() or idx.read_text(encoding="utf-8") != idx_text:
        idx.write_text(idx_text, encoding="utf-8")
        changed.append(idx)

    if weeks and weeks[0]["id"] == snap["week"]["id"]:
        latest = Path(data_dir) / "latest.json"
        if _write_if_changed(latest, snap):
            changed.append(latest)
    return changed


# --- per-symbol daily series (for the stock pages) -----------------------------

SERIES_YEARS = 3


def _offset_series(s: pd.Series, nd: int) -> dict[str, Any]:
    """Drop the leading NaNs (look-back not met) and record where the values start."""
    valid = s.notna().to_numpy()
    start = int(valid.argmax()) if valid.any() else len(s)
    return {"start": start, "values": [_clean_nd(v, nd) for v in s.iloc[start:]]}


def _clean_nd(v: Any, nd: int | None) -> Any:
    v = float(v)
    if math.isnan(v) or math.isinf(v):
        return None
    return int(round(v)) if nd is None else round(v, nd)


def symbol_series(bars: pd.DataFrame, as_of: pd.Timestamp, years: int = SERIES_YEARS) -> dict[str, Any] | None:
    """Daily close / 50 & 200 DMA / RSI(14) / volume for the last `years` years up to as_of.

    Indicators are computed on the full cached history and then sliced, so the
    first visible DMA/RSI values are real, not warm-up artefacts. Dates are
    delta-encoded (days since the previous session) to keep pages small.
    """
    df = bars.loc[:as_of]
    if df.empty:
        return None
    c = df["Close"]
    keep = df.index > as_of - pd.DateOffset(years=years)
    idx = df.index[keep]
    days = (idx - idx[0]).days
    return {
        "first_date": idx[0].strftime("%Y-%m-%d"),
        "date_deltas": [int(d) for d in pd.Series(days).diff().fillna(0).astype(int)][1:],
        "close": [_clean_nd(v, 2) for v in c[keep]],
        "volume": [_clean_nd(v, None) for v in df["Volume"][keep]],
        "dma_50": _offset_series(ind.sma(c, 50)[keep], 2),
        "dma_200": _offset_series(ind.sma(c, 200)[keep], 2),
        "rsi_14": _offset_series(ind.rsi(c, 14)[keep], 1),
    }


def write_symbol_series(u: Universe, cache_dir: Path = CACHE_DIR, data_dir: Path = DATA_DIR) -> list[Path]:
    """data/symbols/<cache_name>.json for every constituent, as of the latest benchmark
    session. Symbols with no data get no file; files for symbols that left the
    universe are removed (the directory is fully generated)."""
    bench = read_cache(cache_path(cache_dir, u.benchmark.cache_name))
    if bench.empty:
        raise ComputeFailed("no benchmark data")
    as_of = bench.index[-1]
    out_dir = Path(data_dir) / "symbols"
    out_dir.mkdir(parents=True, exist_ok=True)
    changed, wanted = [], set()
    for inst in u.constituents:
        series = symbol_series(read_cache(cache_path(cache_dir, inst.cache_name)), as_of)
        if series is None:
            continue
        doc = {"symbol": inst.symbol, "as_of": as_of.strftime("%Y-%m-%d"), **series}
        path = out_dir / f"{inst.cache_name}.json"
        wanted.add(path.name)
        text = json.dumps(doc, separators=(",", ":"), ensure_ascii=False) + "\n"
        if not path.exists() or path.read_text(encoding="utf-8") != text:
            path.write_text(text, encoding="utf-8")
            changed.append(path)
    for stale in out_dir.glob("*.json"):
        if stale.name not in wanted:
            stale.unlink()
            changed.append(stale)
    return changed


def backfill_dates(u: Universe, cache_dir: Path, n: int) -> list[date]:
    """Last session of each of the last n weeks in the benchmark's history."""
    bench = read_cache(cache_path(cache_dir, u.benchmark.cache_name))
    last_sessions = bench["Close"].groupby(bench.index.to_period(ind.WEEK_RULE)).apply(lambda s: s.index[-1])
    return [ts.date() for ts in last_sessions.iloc[-n:]]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--universe", type=Path, default=UNIVERSE_PATH)
    ap.add_argument("--cache-dir", type=Path, default=CACHE_DIR)
    ap.add_argument("--data-dir", type=Path, default=DATA_DIR)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--as-of", type=date.fromisoformat, help="build the week containing this date")
    g.add_argument("--backfill", type=int, metavar="N", help="build the last N weeks")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    u = load_universe(args.universe)
    targets = backfill_dates(u, args.cache_dir, args.backfill) if args.backfill else [args.as_of]
    try:
        for d in targets:
            snap = build_snapshot(u, args.cache_dir, d)
            changed = write_outputs(snap, args.data_dir)
            dq = {k: len(v) for k, v in snap["data_quality"].items() if v}
            log.info("%s (%s..%s, %d sessions) breadth %s %s %s",
                     snap["week"]["id"], snap["week"]["start"], snap["week"]["end"],
                     snap["week"]["sessions"], snap["breadth"], dq or "",
                     "written" if changed else "unchanged")
        n = len(write_symbol_series(u, args.cache_dir, args.data_dir))
        log.info("symbol series: %d file(s) written", n)
    except ComputeFailed as exc:
        log.error("COMPUTE FAILED: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
