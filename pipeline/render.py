"""Stage 3: snapshot JSON -> static site. Standard library only.

    python -m pipeline.render            # data/ -> site/

Output:
    site/index.html              latest week
    site/w/<YYYY-Www>/index.html every week in data/weekly/ (the week picker links here)
    site/s/<SYMBOL>/index.html   one page per constituent of the latest week (pipeline/stock_page.py)
    site/assets/*.<hash>.{css,js} shared stylesheet and script (pipeline/assets/), cacheable forever
    site/data/...                the JSON snapshots, copied verbatim

Every page is complete HTML: tables are rendered in their default order and the
stock charts' default range is drawn as inline SVG, so there is no client-side
fetch, no spinner and no layout shift. JavaScript only sorts rows, opens a stock
from its row, closes the week menu, and redraws charts for other ranges / hover.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from datetime import date, datetime
from html import escape
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote

from .config import DATA_DIR, ROOT, UNIVERSE_PATH

SITE_DIR = ROOT / "site"
MINUS = "−"
DASH = "—"
RSI_OVERBOUGHT, RSI_OVERSOLD = 70, 30


# --- en-IN formatting ---------------------------------------------------------

def group_in(n: int) -> str:
    """Indian digit grouping: 12345678 -> '1,23,45,678'."""
    s = str(abs(int(n)))
    if len(s) <= 3:
        return s
    head, tail = s[:-3], s[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return ",".join(parts) + "," + tail


def fmt_num(x: float | None, dp: int = 2, signed: bool = False) -> str:
    if x is None:
        return DASH
    r = round(abs(x), dp)
    whole, _, frac = f"{r:.{dp}f}".partition(".")
    body = group_in(int(whole)) + (f".{frac}" if dp else "")
    if r == 0:
        return body
    if x < 0:
        return MINUS + body
    return ("+" if signed else "") + body


def fmt_inr(x: float | None, dp: int = 2) -> str:
    return DASH if x is None else ("₹" + fmt_num(x, dp)).replace("₹" + MINUS, MINUS + "₹")


def fmt_pct(x: float | None, dp: int = 2) -> str:
    return DASH if x is None else fmt_num(x, dp, signed=True) + "%"


def fmt_volume_cr(x: float | None) -> str:
    """Shares in crore (1e7), always 2 decimals, so the column has one unit.
    The unit lives in the column header; the full count goes in the tooltip."""
    if x is None:
        return DASH
    if 0 < x < 0.005e7:
        return "<0.01"
    return fmt_num(x / 1e7, 2)


def direction(x: float | None, dp: int = 2) -> str:
    """'up' / 'down' / 'flat' on the value as displayed (so +0.00% is flat)."""
    if x is None:
        return "na"
    r = round(x, dp)
    return "up" if r > 0 else "down" if r < 0 else "flat"


def rsi_class(x: float | None) -> str:
    if x is None:
        return "na"
    return "ob" if x >= RSI_OVERBOUGHT else "os" if x <= RSI_OVERSOLD else ""


def _d(s: str) -> date:
    return date.fromisoformat(s)


def fmt_range(start: str, end: str) -> str:
    a, b = _d(start), _d(end)
    if a == b:
        return f"{b.day} {b:%b %Y}"
    if (a.year, a.month) == (b.year, b.month):
        return f"{a.day}–{b.day} {b:%b %Y}"
    if a.year == b.year:
        return f"{a.day} {a:%b} – {b.day} {b:%b %Y}"
    return f"{a.day} {a:%b %Y} – {b.day} {b:%b %Y}"


def fmt_generated(iso: str) -> str:
    t = datetime.fromisoformat(iso)
    return f"{t.day} {t:%b %Y}, {t:%H:%M} IST"


# --- pieces -------------------------------------------------------------------

def e(x: Any) -> str:
    return escape(str(x), quote=True)


def sparkline(points: list[dict], width: int = 84, height: int = 28) -> str:
    """Week's closes, previous Friday as the dashed baseline. Pure SVG, fixed size."""
    vals = [p["close"] for p in points if p["close"] is not None]
    if len(vals) < 2:
        return ""
    lo, hi = min(vals), max(vals)
    span = (hi - lo) or 1.0
    pad = 3
    xs = [pad + i * (width - 2 * pad) / (len(vals) - 1) for i in range(len(vals))]
    ys = [pad + (hi - v) * (height - 2 * pad) / span for v in vals]
    path = " ".join(f"{'M' if i == 0 else 'L'}{x:.1f} {y:.1f}" for i, (x, y) in enumerate(zip(xs, ys)))
    cls = direction(vals[-1] - vals[0])
    labels = ", ".join(f"{_d(p['date']).strftime('%a')} {fmt_num(p['close'])}" for p in points)
    return (
        f'<svg class="spark {cls}" width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
        f'role="img" aria-label="Daily closes: {e(labels)}">'
        f'<line class="base" x1="{pad}" x2="{width - pad}" y1="{ys[0]:.1f}" y2="{ys[0]:.1f}"/>'
        f'<path d="{path}"/><circle cx="{xs[-1]:.1f}" cy="{ys[-1]:.1f}" r="2.25"/></svg>'
    )


def stat_tile(label: str, value: str, delta: str = "", delta_cls: str = "", extra: str = "",
              title: str = "") -> str:
    t = f' title="{e(title)}"' if title else ""
    d = f'<span class="delta {delta_cls}">{delta}</span>' if delta else ""
    return (f'<div class="stat"{t}><span class="label">{e(label)}</span>'
            f'<span class="value">{value}</span>{d}{extra}</div>')


def summary_strip(s: dict) -> str:
    b, br = s["benchmark"], s["breadth"]
    nifty = stat_tile(
        b["name"], fmt_num(b["close"]),
        f'{fmt_num(b["week_change_pts"], 2, signed=True)} · {fmt_pct(b["week_change_pct"])}',
        direction(b["week_change_pct"]), sparkline(b.get("week_closes", [])),
        title=f'Previous week close {fmt_num(b["prev_week_close"])}')

    def mover(label: str, lst: list[dict]) -> str:
        if not lst:
            return stat_tile(label, DASH)
        m = lst[0]
        return stat_tile(label, f'<span class="sym">{e(m["symbol"])}</span>',
                         fmt_pct(m["week_change_pct"]), direction(m["week_change_pct"]),
                         f'<span class="sub">{fmt_inr(m["close"])}</span>', title=m["name"])

    total = br["advances"] + br["declines"] + br["unchanged"]
    a_w = 100 * br["advances"] / total if total else 0
    d_w = 100 * br["declines"] / total if total else 0
    adbar = (f'<span class="adbar" aria-hidden="true"><span class="a" style="width:{a_w:.2f}%"></span>'
             f'<span class="d" style="width:{d_w:.2f}%"></span></span>')
    unch = f'{br["unchanged"]} unchanged' + (f', {br["no_data"]} no data' if br["no_data"] else "")
    breadth = stat_tile(
        "Advances / Declines",
        f'<span class="up">{br["advances"]}</span><span class="sep">/</span><span class="down">{br["declines"]}</span>',
        "", "", adbar + f'<span class="sub">{e(unch)}</span>',
        title=f'{br["advances"]} advanced, {br["declines"]} declined, {unch}')
    return (f'<section class="strip" aria-label="Week summary">{nifty}'
            f'{mover("Top gainer", s["top_gainers"])}{mover("Top loser", s["top_losers"])}{breadth}</section>')


def movers_block(s: dict, stock_pages: set[str] | None = None) -> str:
    """Top gainers, top losers, and stocks that changed sides of their 200 DMA this week."""
    def row(m: dict, value: str, cls: str, tip: str) -> str:
        sym = e(m["symbol"])
        if stock_pages is None or m["symbol"] in stock_pages:
            sym = f'<a href="{stock_url(m["symbol"])}">{sym}</a>'
        return (f'<li title="{e(tip)}"><span class="msym">{sym}</span><span class="mname">{e(m["name"])}</span>'
                f'<span class="sval {cls}">{value}</span></li>')

    def week_row(m: dict) -> str:
        v = m["week_change_pct"]
        return row(m, fmt_pct(v), direction(v), f'{m["name"]}: {fmt_pct(v)} this week, close {fmt_inr(m["close"])}')

    def cross_row(m: dict) -> str:
        up = m["direction"] == "above"
        return row(m, f'{"↑ Above" if up else "↓ Below"}', "up" if up else "down",
                   f'{m["name"]}: crossed {m["direction"]}, close {fmt_inr(m["close"])}, '
                   f'200 DMA {fmt_inr(m["dma_200"])} ({fmt_pct(m["pct_vs_dma_200"])})')

    def column(key: str, title: str, items: list[str], none: str) -> str:
        return (f'<div class="mcol"><h3 id="h-{key}">{title} <span class="count">{len(items)}</span></h3>'
                f'<ul class="srows" aria-labelledby="h-{key}">{"".join(items) or f"""<li class="none">{none}</li>"""}</ul></div>')

    return (
        '<section class="movers" aria-labelledby="h-movers">'
        '<div class="sechead"><h2 id="h-movers">Biggest movers</h2>'
        '<p class="note">200 DMA: last week\'s final close vs this week\'s</p></div><div class="mcols">'
        + column("topgain", "Top gainers", [week_row(m) for m in s["top_gainers"]], "No stock gained")
        + column("toploss", "Top losers", [week_row(m) for m in s["top_losers"]], "No stock fell")
        + column("cross200", "Crossed 200 DMA", [cross_row(m) for m in s["dma_200_crosses"]], "No stock crossed")
        + '</div></section>')


def sectors_block(s: dict, labels: dict[str, str]) -> str:
    secs = s["sectors"]
    if not secs:
        return ""
    # One scale for both columns so bar lengths compare across them.
    peak = max(abs(x["mean_week_change_pct"]) for x in secs) or 1.0

    def row(x: dict) -> str:
        v = x["mean_week_change_pct"]
        cls = direction(v)
        name = labels.get(x["sector"], x["sector"])
        tip = (f'{x["sector"]}: {fmt_pct(v)} mean of {x["count"]} '
               f'({x["advances"]} up, {x["declines"]} down)')
        return (f'<li title="{e(tip)}"><span class="sname">{e(name)}</span>'
                f'<span class="track" aria-hidden="true"><span class="bar {cls}" style="--f:{abs(v) / peak:.4f}"></span></span>'
                f'<span class="sval {cls}">{fmt_pct(v)}</span></li>')

    def column(kind: str, title: str, items: list[dict]) -> str:
        body = "".join(row(x) for x in items) or f'<li class="none">No sector {kind[:-1]}ed</li>'
        return (f'<div class="scol {kind}"><h3 id="h-{kind}">{title} <span class="count">{len(items)}</span></h3>'
                f'<ul class="srows" aria-labelledby="h-{kind}">{body}</ul></div>')

    # Gainers: best first. Losers: biggest fall first. Flat (0.00%) sits with gainers.
    gainers = sorted((x for x in secs if round(x["mean_week_change_pct"], 2) >= 0),
                     key=lambda x: (-x["mean_week_change_pct"], x["sector"]))
    losers = sorted((x for x in secs if round(x["mean_week_change_pct"], 2) < 0),
                    key=lambda x: (x["mean_week_change_pct"], x["sector"]))
    return (
        '<section class="sectors" aria-labelledby="h-sectors">'
        '<div class="sechead"><h2 id="h-sectors">Sectors</h2>'
        '<p class="note">Mean weekly change, equal-weighted</p></div>'
        f'<div class="scols">{column("gainers", "Gaining", gainers)}{column("losers", "Losing", losers)}</div>'
        '</section>')


COLUMNS = [  # key, header, type, css class, aria label
    ("symbol", "Symbol", "text", "c-sym", None),
    ("name", "Company", "text", "c-name", None),
    ("close", "Close", "num", "c-num", "Close in rupees"),
    ("week_change_pct", "Week", "num", "c-num", "Weekly change, percent"),
    ("volume_week", "Volume (Cr)", "num", "c-num c-vol", "Shares traded this week, in crore"),
    ("rsi_7", "RSI 7", "num", "c-num", "Relative Strength Index, 7 sessions"),
    ("pct_vs_dma_200", "vs 200 DMA", "num", "c-num", "Percent above or below the 200-day moving average"),
]
DEFAULT_SORT = "week_change_pct"

DQ_MARK = {
    "insufficient_history": ("†", "Under 200 sessions of history: 200 DMA and 52-week figures blank"),
    "stale": ("‡", "No trade this week: showing last close only"),
    "missing": ("*", "No data from source"),
}


def _sort_value(v: Any) -> str:
    return "" if v is None else e(v)


def table_block(s: dict, stock_pages: set[str] | None = None) -> str:
    rows = sorted(s["constituents"], key=lambda r: (r[DEFAULT_SORT] is None, -(r[DEFAULT_SORT] or 0), r["symbol"]))
    head = []
    for key, label, typ, cls, aria in COLUMNS:
        sort = ' aria-sort="descending"' if key == DEFAULT_SORT else ""
        al = f' aria-label="{e(aria)}"' if aria else ""
        head.append(f'<th scope="col" class="{cls}" data-type="{typ}"{sort}>'
                    f'<button type="button"{al}>{e(label)}<span class="ind" aria-hidden="true"></span></button></th>')
    body = []
    for r in rows:
        mark = ""
        if r["status"] in DQ_MARK:
            sym_, tip = DQ_MARK[r["status"]]
            mark = f'<sup class="dq" title="{e(tip)}">{sym_}</sup>'
        linked = stock_pages is None or r["symbol"] in stock_pages
        sym_cell = (f'<a href="{stock_url(r["symbol"])}">{e(r["symbol"])}</a>' if linked else e(r["symbol"]))
        wk, rsi7, vol = r["week_change_pct"], r["rsi_7"], r["volume_week"]
        rc = rsi_class(rsi7)
        rsi_tip = (' title="Overbought (RSI ≥ 70)"' if rc == "ob" else
                   ' title="Oversold (RSI ≤ 30)"' if rc == "os" else "")
        vol_tip = f' title="{group_in(vol)} shares"' if vol is not None else ""
        body.append(
            "<tr>"
            f'<th scope="row" class="c-sym" data-v="{e(r["symbol"])}">{sym_cell}{mark}</th>'
            f'<td class="c-name" data-v="{e(r["name"])}" title="{e(r["name"])} · {e(r["sector"] or "")}">{e(r["name"])}</td>'
            f'<td class="c-num" data-v="{_sort_value(r["close"])}">{fmt_num(r["close"])}</td>'
            f'<td class="c-num {direction(wk)}" data-v="{_sort_value(wk)}">{fmt_pct(wk)}</td>'
            f'<td class="c-num c-vol" data-v="{_sort_value(vol)}"{vol_tip}>{fmt_volume_cr(vol)}</td>'
            f'<td class="c-num rsi {rc}" data-v="{_sort_value(rsi7)}"{rsi_tip}>{fmt_num(rsi7, 1)}</td>'
            f'<td class="c-num" data-v="{_sort_value(r["pct_vs_dma_200"])}">{fmt_pct(r["pct_vs_dma_200"], 1)}</td>'
            "</tr>")
    n = len(rows)
    return (
        '<section class="cons" aria-labelledby="h-cons">'
        f'<div class="sechead"><h2 id="h-cons">Constituents <span class="count">{n}</span></h2>'
        '<p class="note">Select a heading to sort, a row to open the stock</p></div>'
        '<div class="tablewrap" tabindex="0" role="region" aria-labelledby="h-cons">'
        f'<table id="cons"><caption class="vh">{e(s["universe"])} constituents, week {s["week"]["number"]}. '
        'Sorted by weekly change, descending.</caption>'
        f'<thead><tr>{"".join(head)}</tr></thead><tbody>{"".join(body)}</tbody></table></div>'
        '<p class="vh" aria-live="polite" id="sort-status"></p>'
        f'{footnotes(s)}</section>')


def footnotes(s: dict) -> str:
    notes = []
    for status, syms in s["data_quality"].items():
        if syms:
            mark, tip = DQ_MARK[status]
            notes.append(f'<li><span class="dqm">{mark}</span> {e(tip)}: {e(", ".join(syms))}</li>')
    return f'<ul class="dqnotes">{"".join(notes)}</ul>' if notes else ""


def week_url(week_id: str, latest_id: str) -> str:
    return "/" if week_id == latest_id else f"/w/{week_id}/"


def week_picker(s: dict, weeks: list[dict]) -> str:
    cur = s["week"]["id"]
    latest = weeks[0]["id"] if weeks else cur
    ids = [w["id"] for w in weeks]
    i = ids.index(cur) if cur in ids else 0
    older = weeks[i + 1] if i + 1 < len(weeks) else None
    newer = weeks[i - 1] if i > 0 else None

    def arrow(w: dict | None, glyph: str, rel: str, label: str) -> str:
        if not w:
            return f'<span class="arrow" aria-hidden="true">{glyph}</span>'
        n = int(w["id"].split("W")[1])
        return (f'<a class="arrow" rel="{rel}" href="{week_url(w["id"], latest)}" '
                f'aria-label="{label}: week {n}, {e(fmt_range(w["start"], w["end"]))}">{glyph}</a>')

    items = []
    for w in weeks:
        n = int(w["id"].split("W")[1])
        here = ' aria-current="page"' if w["id"] == cur else ""
        tag = ' <span class="tag">latest</span>' if w["id"] == latest else ""
        items.append(f'<li><a href="{week_url(w["id"], latest)}"{here}>'
                     f'<span class="wn">W{n:02d}</span><span class="wr">{e(fmt_range(w["start"], w["end"]))}</span>{tag}</a></li>')
    return (
        '<nav class="picker" aria-label="Choose week">'
        f'{arrow(older, "‹", "prev", "Previous week")}'
        '<details><summary><span class="vh">Week: </span>'
        f'W{s["week"]["number"]:02d} · {s["week"]["iso_year"]}<span class="caret" aria-hidden="true"></span></summary>'
        f'<ul class="weeks">{"".join(items)}</ul></details>'
        f'{arrow(newer, "›", "next", "Next week")}</nav>')


MARK_SVG = ('<svg class="mark" width="22" height="22" viewBox="0 0 22 22" aria-hidden="true">'
            '<rect x="0.5" y="0.5" width="21" height="21" rx="6"/>'
            '<path d="M4 12.5h3.2l2-5.5 3.2 9 2-5h3.6"/></svg>')
FAVICON = ("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 22 22'%3E"
           "%3Crect width='22' height='22' rx='6' fill='%234f46d8'/%3E%3Cpath d='M4 12.5h3.2l2-5.5 3.2 9 2-5h3.6' "
           "fill='none' stroke='white' stroke-width='1.8' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E")


# --- assets & page shell -------------------------------------------------------

ASSET_SRC = Path(__file__).parent / "assets"
ASSET_FILES = {"css": "site.css", "js": "app.js"}


def asset_urls() -> dict[str, str]:
    """Content-hashed URLs, so /assets/* can be cached forever."""
    out = {}
    for key, name in ASSET_FILES.items():
        data = (ASSET_SRC / name).read_bytes()
        stem, ext = name.rsplit(".", 1)
        out[key] = f"/assets/{stem}.{hashlib.sha256(data).hexdigest()[:10]}.{ext}"
    return out


def write_assets(out: Path, urls: dict[str, str]) -> None:
    for key, name in ASSET_FILES.items():
        target = Path(out) / urls[key].lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ASSET_SRC / name, target)


def stock_url(symbol: str) -> str:
    return f"/s/{quote(symbol, safe='')}/"


def page_shell(*, title: str, desc: str, canonical: str, assets: dict[str, str], universe: str,
               nav: str, main: str, footer_extra: str = "", body_class: str = "") -> str:
    cls = f' class="{body_class}"' if body_class else ""
    return f"""<!DOCTYPE html>
<html lang="en-IN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(title)}</title>
<meta name="description" content="{e(desc)}">
<meta name="color-scheme" content="light dark">
<meta name="theme-color" content="#fbfbf9" media="(prefers-color-scheme: light)">
<meta name="theme-color" content="#111214" media="(prefers-color-scheme: dark)">
<link rel="canonical" href="{canonical}">
<link rel="icon" href="{FAVICON}">
<link rel="stylesheet" href="{assets["css"]}">
<script defer src="{assets["js"]}"></script>
</head>
<body{cls}>
<header class="topbar"><div class="top">
  <a class="brand" href="/">{MARK_SVG}<span class="word">Weekly Pulse</span><span class="uni">{e(universe)}</span></a>
  {nav}
</div></header>
<main>
{main}
</main>
<footer>
  <p>Prices from Yahoo Finance (NSE), split-adjusted. Week change is against the previous week's final close.
  RSI uses Wilder's smoothing; DMAs are simple averages of the last 50 / 200 sessions. Not investment advice.</p>
  {footer_extra}
</footer>
</body>
</html>
"""


def render_page(s: dict, weeks: list[dict], sector_labels: dict[str, str] | None = None,
                assets: dict[str, str] | None = None, stock_pages: set[str] | None = None) -> str:
    """Weekly page. `stock_pages`: symbols that have a /s/<SYMBOL>/ page (None = all)."""
    w = s["week"]
    rng = fmt_range(w["start"], w["end"])
    latest_id = weeks[0]["id"] if weeks else w["id"]
    sessions = f'{w["sessions"]} session{"s" if w["sessions"] != 1 else ""}'
    b = s["benchmark"]
    main = f"""  <div class="title">
    <h1><span class="wk">Week {w["number"]}</span> <span class="rng">{e(rng)}</span></h1>
    <p class="meta"><span>NSE close</span><span>{sessions}</span><span class="gen">Generated <time datetime="{e(s["generated_at"])}">{e(fmt_generated(s["generated_at"]))}</time></span></p>
  </div>
  {summary_strip(s)}
  {movers_block(s, stock_pages)}
  {sectors_block(s, sector_labels or {})}
  {table_block(s, stock_pages)}"""
    return page_shell(
        title=f'{s["universe"]} · Week {w["number"]} · {rng} — Weekly Pulse',
        desc=(f'{b["name"]} {fmt_num(b["close"])} ({fmt_pct(b["week_change_pct"])}) for the week of {rng}. '
              f'{s["breadth"]["advances"]} advances, {s["breadth"]["declines"]} declines.'),
        canonical=week_url(w["id"], latest_id), assets=assets or asset_urls(), universe=s["universe"],
        nav=week_picker(s, weeks), main=main,
        footer_extra=f'<p><a href="/data/weekly/{e(w["id"])}.json">This week as JSON</a></p>')


# --- build --------------------------------------------------------------------

def load_weeks(data_dir: Path) -> list[dict]:
    idx = Path(data_dir) / "weekly" / "index.json"
    return json.loads(idx.read_text(encoding="utf-8"))["weeks"] if idx.exists() else []


def load_sector_labels(path: Path = UNIVERSE_PATH) -> dict[str, str]:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8")).get("sector_labels", {})
    except FileNotFoundError:
        return {}


def build(data_dir: Path = DATA_DIR, out: Path = SITE_DIR, universe_path: Path = UNIVERSE_PATH) -> list[Path]:
    """Render every weekly page and one page per constituent of the latest week."""
    from .config import Instrument
    from .stock_page import render_stock_page

    data_dir, out = Path(data_dir), Path(out)
    weeks = load_weeks(data_dir)
    if not weeks:
        raise SystemExit(f"no snapshots in {data_dir / 'weekly'}; run `python -m pipeline.compute` first")
    labels = load_sector_labels(universe_path)
    if out.exists():
        shutil.rmtree(out)
    assets = asset_urls()
    write_assets(out, assets)
    written: list[Path] = []

    def put(rel: str, html: str) -> None:
        target = out / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(html, encoding="utf-8")
        written.append(target)

    # Stock pages: every constituent of the latest week (they show current data).
    latest = json.loads((data_dir / weeks[0]["file"]).read_text(encoding="utf-8"))
    stock_pages = set()
    hint = "data/symbols/ is generated from data/cache/: run `python -m pipeline.compute` first"
    for row in latest["constituents"]:
        f = data_dir / "symbols" / f"{Instrument(row['symbol'], '', None).cache_name}.json"
        series = None
        if row["status"] != "missing":  # every symbol with cached bars must have a series file
            if not f.exists():
                raise SystemExit(f"missing {f}; {hint}")
            series = json.loads(f.read_text(encoding="utf-8"))
            if series["as_of"] < latest["as_of"]:
                raise SystemExit(f"{f.name} is as of {series['as_of']} but the latest week ends "
                                 f"{latest['as_of']}; {hint}")
        put(f"s/{row['symbol']}/index.html",
            render_stock_page(row, series, latest, assets, labels.get(row["sector"] or "")))
        stock_pages.add(row["symbol"])

    for w in weeks:
        snap = latest if w is weeks[0] else json.loads((data_dir / w["file"]).read_text(encoding="utf-8"))
        html = render_page(snap, weeks, labels, assets, stock_pages)
        put(f"w/{w['id']}/index.html", html)
        if w is weeks[0]:
            put("index.html", html)
    shutil.copytree(data_dir / "weekly", out / "data" / "weekly")
    if (data_dir / "latest.json").exists():
        shutil.copy2(data_dir / "latest.json", out / "data" / "latest.json")
    return written


def main(argv: Iterable[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data-dir", type=Path, default=DATA_DIR)
    ap.add_argument("--out", type=Path, default=SITE_DIR)
    args = ap.parse_args(list(argv) if argv is not None else None)
    pages = build(args.data_dir, args.out)
    total = sum(f.stat().st_size for f in args.out.rglob("*") if f.is_file())
    stocks = sum(1 for p in pages if "/s/" in p.as_posix())
    print(f"rendered {len(pages)} pages ({stocks} stock pages) into {args.out}; site total {total / 1024:.0f} KiB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
