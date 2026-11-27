"""Per-stock pages (/s/<SYMBOL>/). Standard library only.

The page is complete without JavaScript: the default range (1Y) is drawn here as
inline SVG. The full 3-year series is embedded as JSON, and pipeline/assets/app.js
redraws other ranges and drives the hover crosshair *with the same geometry*.
The functions marked [JS] have a line-for-line twin in app.js (`chartModel`);
tests/test_stock_page.py checks in a real browser that both draw identical paths.

Geometry: every panel is an SVG with viewBox width VB_W, stretched horizontally
(preserveAspectRatio="none", non-scaling strokes) and drawn 1:1 vertically, so
y coordinates are CSS pixels. Text (axis labels, tooltip) is HTML, so it never
distorts. Session i of n sits at the centre of its slot: x = (i - i0 + 0.5) * VB_W / n.
"""
from __future__ import annotations

import json
import math
from datetime import date, timedelta
from typing import Any

from .render import (DASH, direction, e, fmt_inr, fmt_num, fmt_pct, fmt_range, fmt_volume_cr, group_in,
                     page_shell, rsi_class, stock_url)

VB_W = 1000
PANEL_H = {"price": 220, "rsi": 76, "vol": 56}
PAD = 8
RANGES = [("3M", 92), ("6M", 183), ("1Y", 365), ("3Y", None)]
DEFAULT_RANGE = "1Y"
MONTH_STEP = {"3M": 1, "6M": 1, "1Y": 2, "3Y": 6}


# --- series ------------------------------------------------------------------

def decode_dates(series: dict) -> list[date]:
    d = date.fromisoformat(series["first_date"])
    out = [d]
    for delta in series["date_deltas"]:
        d = d + timedelta(days=delta)
        out.append(d)
    return out


def expand(offset_series: dict, n: int) -> list[float | None]:
    return [None] * offset_series["start"] + list(offset_series["values"])


def range_start(dates: list[date], days: int | None) -> int:  # [JS] rangeStart
    if days is None:
        return 0
    cutoff = dates[-1] - timedelta(days=days)
    for i, d in enumerate(dates):
        if d > cutoff:
            return i
    return len(dates) - 1


# --- geometry ----------------------------------------------------------------

def f1(v: float) -> str:  # [JS] f1
    """One decimal, rounding half up via floor(x*10 + 0.5): the same float ops as
    JS Math.round, so Python and the browser emit identical path strings."""
    r = math.floor(v * 10 + 0.5) / 10
    return f"{r:.1f}" if r else "0.0"


def f2(v: float) -> str:  # [JS] f2
    r = math.floor(v * 100 + 0.5) / 100
    return f"{r:.2f}" if r else "0.00"


def nice_step(span: float, count: int = 4) -> float:  # [JS] niceStep
    raw = span / count
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        if raw <= m * mag + 1e-12:
            return m * mag
    return 10 * mag


def price_domain(vals: list[float]) -> tuple[float, float]:  # [JS] priceDomain
    lo, hi = min(vals), max(vals)
    span = hi - lo or abs(hi) * 0.02 or 1.0
    return lo - span * 0.06, hi + span * 0.06


def ticks(lo: float, hi: float) -> tuple[list[float], float]:  # [JS] ticks
    step = nice_step(hi - lo)
    t = math.ceil(lo / step) * step
    out = []
    while t <= hi + 1e-9:
        out.append(math.floor(t * 1e6 + 0.5) / 1e6)
        t += step
    return out, step


def line_path(vals: list[float | None], i0: int, n: int, y) -> str:  # [JS] linePath
    slot = VB_W / (n - i0)
    parts, pen = [], False
    for i in range(i0, n):
        v = vals[i]
        if v is None:
            pen = False
            continue
        parts.append(("L" if pen else "M") + f1((i - i0 + 0.5) * slot) + " " + f1(y(v)))
        pen = True
    return "".join(parts)


def chart_model(dates: list[date], close: list[float], d50: list, d200: list, rsi14: list,
                vol: list[int], range_key: str) -> dict[str, Any]:  # [JS] chartModel
    n = len(close)
    i0 = range_start(dates, dict(RANGES)[range_key])
    slot = VB_W / (n - i0)

    # price panel
    H = PANEL_H["price"]
    seen = [v for arr in (close, d50, d200) for v in arr[i0:] if v is not None]
    lo, hi = price_domain(seen)
    py = lambda v: PAD + (hi - v) / (hi - lo) * (H - 2 * PAD)
    tvals, step = ticks(lo, hi)
    dp = 0 if step >= 1 else 2
    yticks = [(f1(py(t)), fmt_num(t, dp)) for t in tvals]
    grid = "".join(f"M0 {f1(py(t))}H{VB_W}" for t in tvals)

    # RSI panel: fixed 0..100
    RH = PANEL_H["rsi"]
    ry = lambda v: PAD + (100 - v) / 100 * (RH - 2 * PAD)

    # volume panel
    VH = PANEL_H["vol"]
    vmax = max((v for v in vol[i0:] if v), default=1) or 1
    up, down = [], []
    bw = slot * 0.7
    for i in range(i0, n):
        v = vol[i] or 0
        h = v / vmax * (VH - PAD)
        x = (i - i0 + 0.5) * slot - bw / 2
        seg = "M" + f1(x) + " " + f1(VH) + "v" + f1(-h) + "h" + f1(bw) + "v" + f1(h) + "z"
        (down if i > 0 and close[i] < close[i - 1] else up).append(seg)

    # month ticks
    step_m = MONTH_STEP[range_key]
    xticks = []
    for i in range(i0 + 1, n):
        d, p = dates[i], dates[i - 1]
        if d.month != p.month and (d.month - 1) % step_m == 0:
            left = (i - i0 + 0.5) / (n - i0) * 100
            if 3 <= left <= 97:
                xticks.append((f2(left), str(d.year) if d.month == 1 else d.strftime("%b")))

    return {
        "i0": i0,
        "close": line_path(close, i0, n, py),
        "d50": line_path(d50, i0, n, py),
        "d200": line_path(d200, i0, n, py),
        "grid": grid,
        "yticks": yticks,
        "rsi": line_path(rsi14, i0, n, ry),
        "r70": f1(ry(70)), "r30": f1(ry(30)),
        "vol_up": "".join(up), "vol_down": "".join(down),
        "vmax": vmax,
        "xticks": xticks,
    }


# --- markup ------------------------------------------------------------------

def _svg(panel: str, inner: str, label: str) -> str:
    h = PANEL_H[panel]
    return (f'<svg class="pn pn-{panel}" viewBox="0 0 {VB_W} {h}" preserveAspectRatio="none" '
            f'width="100%" height="{h}" aria-hidden="true" focusable="false">{inner}</svg>')


def price_svg(m: dict) -> str:  # [JS] priceSvg
    return (f'<path class="grid" d="{m["grid"]}"/>'
            f'<path class="ln d200" d="{m["d200"]}"/><path class="ln d50" d="{m["d50"]}"/>'
            f'<path class="ln close" d="{m["close"]}"/>')


def rsi_svg(m: dict) -> str:  # [JS] rsiSvg
    return (f'<rect class="band" x="0" y="{m["r70"]}" width="{VB_W}" height="{f1(float(m["r30"]) - float(m["r70"]))}"/>'
            f'<path class="lvl" d="M0 {m["r70"]}H{VB_W}M0 {m["r30"]}H{VB_W}"/>'
            f'<path class="ln rsi" d="{m["rsi"]}"/>')


def vol_svg(m: dict) -> str:  # [JS] volSvg
    return f'<path class="vb up" d="{m["vol_up"]}"/><path class="vb down" d="{m["vol_down"]}"/>'


def yticks_html(m: dict) -> str:  # [JS] yTicksHtml
    return "".join(f'<span style="top:{t}px">{lab}</span>' for t, lab in m["yticks"])


def xticks_html(m: dict) -> str:  # [JS] xTicksHtml
    return "".join(f'<span style="left:{left}%">{lab}</span>' for left, lab in m["xticks"])


def chart_block(sym: str, series: dict) -> str:
    dates = decode_dates(series)
    n = len(series["close"])
    close, vol = series["close"], series["volume"]
    d50, d200, r14 = (expand(series[k], n) for k in ("dma_50", "dma_200", "rsi_14"))
    m = chart_model(dates, close, d50, d200, r14, vol, DEFAULT_RANGE)
    ranges = "".join(
        f'<button type="button" data-range="{k}" aria-pressed="{"true" if k == DEFAULT_RANGE else "false"}">{k}</button>'
        for k, _ in RANGES)
    has200 = any(v is not None for v in d200)
    legend = ('<li><i class="sw close"></i>Close</li><li><i class="sw d50"></i>50 DMA</li>'
              + ('<li><i class="sw d200"></i>200 DMA</li>' if has200 else ""))
    first, last = dates[m["i0"]], dates[-1]
    aria = (f"Daily closes of {sym} from {first:%d %b %Y} to {last:%d %b %Y}, with 50- and 200-day "
            f"moving averages, RSI 14 and volume. Use arrow keys to inspect days.")
    data = json.dumps(series, separators=(",", ":"))
    return f"""<section class="chart" data-range="{DEFAULT_RANGE}" aria-labelledby="h-chart">
  <div class="chead">
    <h2 id="h-chart" class="vh">Price history</h2>
    <ul class="legend">{legend}</ul>
    <div class="ranges" role="group" aria-label="Chart range">{ranges}</div>
  </div>
  <div class="plot">
    <div class="pcol" tabindex="0" role="img" aria-label="{e(aria)}">
      <div class="panel">{_svg("price", price_svg(m), "Price")}</div>
      <div class="panel"><span class="plabel">RSI 14</span>{_svg("rsi", rsi_svg(m), "RSI")}</div>
      <div class="panel"><span class="plabel">Volume</span>{_svg("vol", vol_svg(m), "Volume")}</div>
      <div class="xaxis" aria-hidden="true">{xticks_html(m)}</div>
      <div class="xhair" hidden></div>
      <div class="tip" hidden></div>
    </div>
    <div class="ycol" aria-hidden="true">
      <div class="yl yl-price">{yticks_html(m)}</div>
      <div class="yl yl-rsi"><span style="top:{m["r70"]}px">70</span><span style="top:{m["r30"]}px">30</span></div>
      <div class="yl yl-vol"><span class="vmax" style="top:{PAD}px">{fmt_volume_cr(m["vmax"])} Cr</span></div>
    </div>
  </div>
  <p class="tipnote" aria-live="polite"></p>
  <script type="application/json" id="series">{data}</script>
</section>"""


def stat(label: str, value: str, sub: str = "", cls: str = "", title: str = "") -> str:
    t = f' title="{e(title)}"' if title else ""
    s = f'<dd class="sub">{sub}</dd>' if sub else ""
    return f'<div class="kstat"{t}><dt>{e(label)}</dt><dd class="kv {cls}">{value}</dd>{s}</div>'


def key_stats(r: dict) -> str:
    def rsi_cell(v):
        c = rsi_class(v)
        hint = "Overbought" if c == "ob" else "Oversold" if c == "os" else ""
        return fmt_num(v, 1), (f"rsi {c}" if c not in ("", "na") else ""), hint

    r7v, r7c, r7h = rsi_cell(r["rsi_7"])
    r14v, r14c, r14h = rsi_cell(r["rsi_14"])
    vol = r["volume_week"]
    ratio = r["volume_vs_10w_avg"]
    items = [
        stat("RSI 7", r7v, r7h, r7c),
        stat("RSI 14", r14v, r14h, r14c),
        stat("vs 50 DMA", fmt_pct(r["pct_vs_dma_50"], 1), f'50 DMA {fmt_inr(r["dma_50"])}' if r["dma_50"] else ""),
        stat("vs 200 DMA", fmt_pct(r["pct_vs_dma_200"], 1), f'200 DMA {fmt_inr(r["dma_200"])}' if r["dma_200"] else ""),
        stat("52W high", fmt_inr(r["high_52w"]),
             f'{fmt_pct(r["pct_from_high_52w"], 1)} from high' if r["pct_from_high_52w"] is not None else ""),
        stat("52W low", fmt_inr(r["low_52w"]),
             f'{fmt_pct(r["pct_from_low_52w"], 1)} above low' if r["pct_from_low_52w"] is not None else ""),
        stat("ATR 14", fmt_pct(r["atr_14_pct"]).lstrip("+") if r["atr_14_pct"] is not None else DASH,
             f'{fmt_inr(r["atr_14"])} a day' if r["atr_14"] is not None else "",
             title="Average true range as a share of price"),
        stat("Volume (week)", f"{fmt_volume_cr(vol)} Cr" if vol is not None else DASH,
             f"{fmt_num(ratio, 2)}× 10-week avg" if ratio is not None else "",
             title=f"{group_in(vol)} shares" if vol is not None else ""),
    ]
    return (f'<section class="kstats" aria-labelledby="h-stats"><h2 id="h-stats" class="sechead-h">Key stats</h2>'
            f'<dl>{"".join(items)}</dl></section>')


STATUS_NOTE = {
    "insufficient_history": "Under 200 sessions of history: the 200 DMA and 52-week figures are blank.",
    "stale": "No trade this week: showing the last available close.",
    "missing": "No price data from the source this week.",
}


def render_stock_page(row: dict, series: dict | None, snap: dict, assets: dict[str, str],
                      sector_label: str | None = None) -> str:
    sym = row["symbol"]
    w = snap["week"]
    wk = row["week_change_pct"]
    rng = fmt_range(w["start"], w["end"])
    back = (f'<a class="back" href="/"><span aria-hidden="true">←</span> '
            f'Week {w["number"]}<span class="backr"> · {e(rng)}</span></a>')
    note = STATUS_NOTE.get(row["status"], "")
    as_of = row.get("last_date") or snap["as_of"]
    head = f"""  <div class="shead">
    <div class="sid">
      <h1><span class="ssym">{e(sym)}</span></h1>
      <p class="sname2">{e(row["name"])}<span class="ssec">{e(sector_label or row["sector"] or "")}</span></p>
    </div>
    <div class="sprice">
      <span class="slast">{fmt_inr(row["close"])}</span>
      <span class="schg {direction(wk)}">{fmt_pct(wk)} <span class="sw2">this week</span></span>
      <span class="sasof">NSE close, {date.fromisoformat(as_of):%d %b %Y}</span>
    </div>
  </div>
  {f'<p class="snote">{e(note)}</p>' if note else ""}"""
    chart = chart_block(sym, series) if series and len(series["close"]) >= 2 else \
        '<p class="snote">Not enough price history to draw a chart.</p>'
    main = head + "\n  " + chart + "\n  " + key_stats(row)
    return page_shell(
        title=f"{sym} · {row['name']} — Weekly Pulse",
        desc=f"{row['name']} ({sym}) closed at {fmt_inr(row['close'])}, {fmt_pct(wk)} for the week of {rng}.",
        canonical=stock_url(sym), assets=assets, universe=snap["universe"], nav=back, main=main,
        body_class="stock")
