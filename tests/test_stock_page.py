"""Stock pages: chart geometry, Python/JS parity, page content, site wiring."""
from __future__ import annotations

import copy
import json
import shutil
import subprocess
from datetime import date, timedelta
from pathlib import Path

import pytest

from pipeline import render as R
from pipeline import stock_page as SP
from pipeline.config import Instrument

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
APP_JS = ROOT / "pipeline" / "assets" / "app.js"
SYMBOLS: Path | None = None


@pytest.fixture(autouse=True, scope="module")
def _symbols_dir(built_data):
    global SYMBOLS
    SYMBOLS = built_data / "symbols"


def load_series(sym: str) -> dict:
    return json.loads((SYMBOLS / f"{Instrument(sym, '', None).cache_name}.json").read_text())


def model(series: dict, key: str) -> dict:
    n = len(series["close"])
    dates = SP.decode_dates(series)
    return SP.chart_model(dates, series["close"], SP.expand(series["dma_50"], n), SP.expand(series["dma_200"], n),
                          SP.expand(series["rsi_14"], n), series["volume"], key)


@pytest.fixture(scope="module")
def latest():
    return json.loads((DATA / "latest.json").read_text())


# --- geometry -----------------------------------------------------------------

@pytest.mark.parametrize("v,out", [(0.25, "0.3"), (0.35, "0.4"), (-0.04, "0.0"), (-0.05, "0.0"),
                                   (-0.06, "-0.1"), (12.349, "12.3"), (0, "0.0"), (999.95, "1000.0")])
def test_f1_rounds_half_up_without_negative_zero(v, out):
    assert SP.f1(v) == out


@pytest.mark.parametrize("span,step", [(400, 100), (420, 200), (80, 20), (9, 2.5), (0.9, 0.25), (3000, 1000)])
def test_nice_step(span, step):
    assert SP.nice_step(span) == pytest.approx(step)


def test_ticks_inside_domain_and_evenly_spaced():
    t, step = SP.ticks(1148.3, 1645.9)     # span 497.6 -> raw step 124 -> 200
    assert step == 200 and t == [1200, 1400, 1600]
    t, step = SP.ticks(1148.3, 1545.9)     # span 397.6 -> raw step 99 -> 100
    assert step == 100 and t == [1200, 1300, 1400, 1500]


def test_decode_dates_and_range_start():
    s = {"first_date": "2026-11-20", "date_deltas": [3, 2, 1, 1]}
    d = SP.decode_dates(s)
    assert d == [date(2026, 11, 20), date(2026, 11, 23), date(2026, 11, 25), date(2026, 11, 26), date(2026, 11, 27)]
    assert SP.range_start(d, 5) == 1          # cutoff 22 Nov: first session after it is 23 Nov
    assert SP.range_start(d, 2) == 3          # cutoff 25 Nov itself is excluded: starts 26 Nov
    assert SP.range_start(d, None) == 0


def test_line_path_lifts_pen_over_gaps():
    path = SP.line_path([1.0, None, 3.0, 4.0], 0, 4, lambda v: v)
    assert path == "M125.0 1.0M625.0 3.0L875.0 4.0"


def test_chart_model_geometry_bounds():
    s = load_series("RELIANCE")
    for key, _ in SP.RANGES:
        m = model(s, key)
        n = len(s["close"]) - m["i0"]
        pts = [tuple(map(float, seg.split(" "))) for seg in m["close"][1:].replace("M", "L").split("L")]
        assert len(pts) == n
        assert all(0 < x < SP.VB_W for x, _ in pts)
        assert all(SP.PAD - 0.05 <= y <= SP.PANEL_H["price"] - SP.PAD + 0.05 for _, y in pts)
        assert m["vol_up"].count("z") + m["vol_down"].count("z") == n
        assert all(3 <= float(left) <= 97 for left, _ in m["xticks"])


def test_chart_ranges_cover_expected_spans():
    s = load_series("RELIANCE")
    d = SP.decode_dates(s)
    spans = {k: (d[-1] - d[model(s, k)["i0"]]).days for k, _ in SP.RANGES}
    assert spans["3M"] <= 92 and spans["6M"] <= 183 and spans["1Y"] <= 365
    assert spans["3Y"] == (d[-1] - d[0]).days
    assert spans["3M"] < spans["6M"] < spans["1Y"] < spans["3Y"]


def test_january_ticks_show_the_year():
    # Fixed dates, not the live series: its 3-year window rolls forward, so years drop out of it.
    start, end = date(2023, 10, 2), date(2026, 9, 30)
    days = [d for i in range((end - start).days + 1) if (d := start + timedelta(days=i)).weekday() < 5]
    n = len(days)
    blank = [None] * n
    m = SP.chart_model(days, [100 + i % 7 for i in range(n)], blank, blank, blank, [10] * n, "3Y")
    assert [lab for _, lab in m["xticks"]] == ["2024", "Jul", "2025", "Jul", "2026", "Jul"]


def test_volume_bars_coloured_by_day_direction():
    s = {"first_date": "2026-11-23", "date_deltas": [1, 1, 1], "close": [100, 101, 99, 99],
         "volume": [10, 20, 30, 40], "dma_50": {"start": 4, "values": []},
         "dma_200": {"start": 4, "values": []}, "rsi_14": {"start": 4, "values": []}}
    m = model(s, "3Y")
    assert m["vol_up"].count("z") == 3 and m["vol_down"].count("z") == 1  # only 101 -> 99 is down


# --- Python / JavaScript parity ------------------------------------------------

def js_models(series_by_sym: dict[str, dict], keys: list[str]) -> dict:
    src = APP_JS.read_text()
    core = src[src.index("/*<chart-core>"):src.index("/*</chart-core>*/")]
    prog = (
        "const fs=require('fs');const input=JSON.parse(fs.readFileSync(0,'utf8'));"
        "const lib=new Function(" + json.dumps(core + "\nreturn {chartModel,decode,expand};") + ")();"
        "const out={};for(const [sym,S] of Object.entries(input.series)){const n=S.close.length;out[sym]={};"
        "for(const k of input.keys){const m=lib.chartModel(lib.decode(S),S.close,lib.expand(S.dma_50,n),"
        "lib.expand(S.dma_200,n),lib.expand(S.rsi_14,n),S.volume,k);delete m.py;delete m.n;out[sym][k]=m}}"
        "process.stdout.write(JSON.stringify(out));")
    res = subprocess.run(["node", "-e", prog], input=json.dumps({"series": series_by_sym, "keys": keys}),
                         capture_output=True, text=True, check=True)
    return json.loads(res.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_js_chart_model_matches_python_exactly():
    syms = ["RELIANCE", "M&M", "TMPV", "BAJAJ-AUTO", "ETERNAL"]
    series = {s: load_series(s) for s in syms}
    keys = [k for k, _ in SP.RANGES]
    js = js_models(series, keys)
    for sym in syms:
        for k in keys:
            py = model(series[sym], k)
            py = {**py, "yticks": [list(t) for t in py["yticks"]], "xticks": [list(t) for t in py["xticks"]]}
            assert js[sym][k] == py, f"{sym} {k}"


# --- page content -------------------------------------------------------------

def test_stock_page_content(latest):
    row = next(r for r in latest["constituents"] if r["symbol"] == "RELIANCE")
    series = load_series("RELIANCE")
    html = SP.render_stock_page(row, series, latest, R.asset_urls(), "Oil & Gas")
    assert '<span class="ssym">RELIANCE</span>' in html and "Reliance Industries" in html and "Oil &amp; Gas" in html
    assert R.fmt_inr(row["close"]) in html and R.fmt_pct(row["week_change_pct"]) in html
    assert html.count('<svg class="pn ') == 3
    assert [b for b in ("3M", "6M", "1Y", "3Y") if f'data-range="{b}" aria-pressed="true"' in html] == ["1Y"]
    embedded = html.split('<script type="application/json" id="series">')[1].split("</script>")[0]
    assert json.loads(embedded) == series
    for label in ("RSI 7", "RSI 14", "vs 50 DMA", "vs 200 DMA", "52W high", "52W low", "ATR 14"):
        assert f"<dt>{label}</dt>" in html
    assert R.fmt_pct(row["pct_vs_dma_200"], 1) in html and R.fmt_inr(row["high_52w"]) in html
    back = html.split('<a class="back" href="/">')[1].split("</a>")[0]
    assert f'Week {latest["week"]["number"]}<' in back               # latest.json moves on every week
    body = html.split("<body", 1)[1]
    for bad in (">None<", "NaN", "undefined", ">nan<"):
        assert bad not in body


def test_stock_page_degrades_for_short_and_missing_history(latest):
    row = copy.deepcopy(next(r for r in latest["constituents"] if r["symbol"] == "TCS"))
    row.update(status="insufficient_history", dma_200=None, pct_vs_dma_200=None, high_52w=None,
               low_52w=None, pct_from_high_52w=None, pct_from_low_52w=None)
    s = load_series("TCS")
    short = {**s, "first_date": s["first_date"], "date_deltas": s["date_deltas"][-59:], "close": s["close"][-60:],
             "volume": s["volume"][-60:], "dma_50": {"start": 49, "values": s["dma_50"]["values"][-11:]},
             "dma_200": {"start": 60, "values": []}, "rsi_14": {"start": 14, "values": s["rsi_14"]["values"][-46:]}}
    html = SP.render_stock_page(row, short, latest, R.asset_urls())
    assert "Under 200 sessions" in html and "200 DMA</li>" not in html   # no legend entry without a line
    assert html.count('<svg class="pn ') == 3
    missing = {**row, "status": "missing", "close": None, "week_change_pct": None}
    html2 = SP.render_stock_page(missing, None, latest, R.asset_urls())
    assert "No price data" in html2 and "<svg class=\"pn" not in html2


def test_site_has_a_linked_page_per_stock(tmp_path, latest, built_data):
    out = tmp_path / "site"
    R.build(built_data, out)
    syms = [r["symbol"] for r in latest["constituents"]]
    for sym in syms:
        assert (out / "s" / sym / "index.html").exists(), sym
    weekly = (out / "index.html").read_text()
    for sym in syms:
        assert f'<a href="{R.stock_url(sym)}">' in weekly
    assert 'href="/s/M%26M/"' in weekly and (out / "s" / "M&M" / "index.html").exists()
    css = [p.name for p in (out / "assets").iterdir()]
    assert any(n.startswith("site.") and n.endswith(".css") for n in css)
    assert any(n.startswith("app.") and n.endswith(".js") for n in css)
    assert "<style>" not in weekly and 'rel="stylesheet" href="/assets/site.' in weekly
