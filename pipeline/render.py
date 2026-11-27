"""Stage 3: snapshot JSON -> static site. Standard library only (runs on Vercel's build image).

    python -m pipeline.render            # data/ -> site/

Output:
    site/index.html              latest week
    site/w/<YYYY-Www>/index.html every week in data/weekly/ (the week picker links here)
    site/data/...                the JSON snapshots, copied verbatim

Every page is complete HTML: the table is rendered in its default order (week %
descending), so there is no client-side fetch, no spinner and no layout shift.
The only JavaScript sorts rows already in the DOM and closes the week menu.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import date, datetime
from html import escape
from pathlib import Path
from typing import Any, Iterable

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


def table_block(s: dict) -> str:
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
        wk, rsi7, vol = r["week_change_pct"], r["rsi_7"], r["volume_week"]
        rc = rsi_class(rsi7)
        rsi_tip = (' title="Overbought (RSI ≥ 70)"' if rc == "ob" else
                   ' title="Oversold (RSI ≤ 30)"' if rc == "os" else "")
        vol_tip = f' title="{group_in(vol)} shares"' if vol is not None else ""
        body.append(
            "<tr>"
            f'<th scope="row" class="c-sym" data-v="{e(r["symbol"])}">{e(r["symbol"])}{mark}</th>'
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
        '<p class="note">Select a column heading to sort</p></div>'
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


def render_page(s: dict, weeks: list[dict], sector_labels: dict[str, str] | None = None) -> str:
    w = s["week"]
    rng = fmt_range(w["start"], w["end"])
    latest_id = weeks[0]["id"] if weeks else w["id"]
    canonical = week_url(w["id"], latest_id)
    sessions = f'{w["sessions"]} session{"s" if w["sessions"] != 1 else ""}'
    title = f'{s["universe"]} · Week {w["number"]} · {rng} — Weekly Pulse'
    b = s["benchmark"]
    desc = (f'{b["name"]} {fmt_num(b["close"])} ({fmt_pct(b["week_change_pct"])}) for the week of {rng}. '
            f'{s["breadth"]["advances"]} advances, {s["breadth"]["declines"]} declines.')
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
<style>{CSS}</style>
</head>
<body>
<header class="topbar"><div class="top">
  <a class="brand" href="/">{MARK_SVG}<span class="word">Weekly Pulse</span><span class="uni">{e(s["universe"])}</span></a>
  {week_picker(s, weeks)}
</div></header>
<main>
  <div class="title">
    <h1><span class="wk">Week {w["number"]}</span> <span class="rng">{e(rng)}</span></h1>
    <p class="meta"><span>NSE close</span><span>{sessions}</span><span class="gen">Generated <time datetime="{e(s["generated_at"])}">{e(fmt_generated(s["generated_at"]))}</time></span></p>
  </div>
  {summary_strip(s)}
  {sectors_block(s, sector_labels or {})}
  {table_block(s)}
</main>
<footer>
  <p>Prices from Yahoo Finance (NSE), split-adjusted. Week change is against the previous week's final close.
  RSI uses Wilder's smoothing; 200 DMA is the simple average of the last 200 sessions. Not investment advice.</p>
  <p><a href="/data/weekly/{e(w["id"])}.json">This week as JSON</a></p>
</footer>
<script>{JS}</script>
</body>
</html>
"""


# --- styles & script ----------------------------------------------------------

CSS = """
:root{
  --bg:#fbfbf9;--raised:#fff;--text:#1c1e22;--muted:#676b73;--hair:#e7e7e2;--hover:#f3f3ee;
  --accent:#4f46d8;--accent-soft:rgba(79,70,216,.09);
  --gain:#05714f;--loss:#c53d22;--gain-bar:#078467;--loss-bar:#e04a2f;--zero:#c4c4bc;
  --sans:system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;
  --serif:"Iowan Old Style","Charter","Palatino Linotype","Book Antiqua",Georgia,serif;
  color-scheme:light dark;
}
@media (prefers-color-scheme:dark){:root{
  --bg:#111214;--raised:#16181b;--text:#e6e7e9;--muted:#979ba3;--hair:#25282c;--hover:#1a1c20;
  --accent:#a29dff;--accent-soft:rgba(162,157,255,.12);
  --gain:#3cc49f;--loss:#ff8061;--gain-bar:#22ad8c;--loss-bar:#f06a45;--zero:#3b3e44;
}}
*,*::before,*::after{box-sizing:border-box}
html{-webkit-text-size-adjust:100%;text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 var(--sans);
  font-variant-numeric:tabular-nums;-webkit-font-smoothing:antialiased}
a{color:inherit}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px;border-radius:4px}
.vh{position:absolute!important;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
.up{color:var(--gain)}.down{color:var(--loss)}.flat,.na{color:var(--muted)}

.top,main,footer{max-width:1040px;margin:0 auto;padding-left:20px;padding-right:20px}
.topbar{border-bottom:1px solid var(--hair)}
.top{display:flex;align-items:center;justify-content:space-between;gap:12px;height:56px}
.brand{display:flex;align-items:center;gap:9px;text-decoration:none;min-width:0}
.mark rect{fill:var(--accent)}.mark path{fill:none;stroke:#fff;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
@media (prefers-color-scheme:dark){.mark path{stroke:#111214}}
.word{font:600 15px/1 var(--serif);letter-spacing:.01em}
.uni{color:var(--muted);font-size:12.5px;padding-left:9px;border-left:1px solid var(--hair);white-space:nowrap}

.picker{display:flex;align-items:center;gap:2px;position:relative}
.arrow{display:grid;place-items:center;width:30px;height:30px;border-radius:8px;text-decoration:none;font-size:19px;line-height:1;color:var(--muted)}
a.arrow:hover{background:var(--hover);color:var(--text)}
span.arrow{opacity:.35}
details{position:relative}
summary{list-style:none;cursor:pointer;display:flex;align-items:center;gap:7px;height:30px;padding:0 10px;
  border:1px solid var(--hair);border-radius:8px;background:var(--raised);font-size:13px;font-weight:550;white-space:nowrap}
summary::-webkit-details-marker{display:none}
summary:hover{border-color:var(--zero)}
.caret{width:6px;height:6px;border-right:1.5px solid var(--muted);border-bottom:1.5px solid var(--muted);transform:translateY(-2px) rotate(45deg)}
details[open] .caret{transform:translateY(1px) rotate(-135deg)}
.weeks{position:absolute;right:0;top:36px;z-index:20;margin:0;padding:4px;list-style:none;width:232px;max-height:min(360px,70vh);overflow:auto;
  background:var(--raised);border:1px solid var(--hair);border-radius:10px;box-shadow:0 10px 30px rgba(0,0,0,.10)}
.weeks a{display:flex;align-items:baseline;gap:10px;padding:6px 9px;border-radius:6px;text-decoration:none;font-size:13px}
.weeks a:hover{background:var(--hover)}
.weeks a[aria-current]{background:var(--accent-soft);color:var(--accent);font-weight:600}
.wn{font-weight:600;min-width:30px}.wr{color:var(--muted);flex:1}
.weeks a[aria-current] .wr{color:inherit}
.tag{font-size:10.5px;text-transform:uppercase;letter-spacing:.06em;color:var(--accent)}

.title{padding:22px 0 14px}
h1{margin:0;font-weight:400;display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 12px}
.wk{font:italic 500 30px/1.1 var(--serif);letter-spacing:-.01em}
.rng{font-size:17px;color:var(--muted)}
.meta{margin:6px 0 0;display:flex;flex-wrap:wrap;gap:4px 0;color:var(--muted);font-size:12.5px}
.meta span+span::before{content:"";display:inline-block;width:3px;height:3px;border-radius:50%;background:var(--zero);margin:0 9px;vertical-align:middle}

.strip{display:grid;grid-template-columns:1.35fr 1fr 1fr 1.2fr;border-top:1px solid var(--hair);border-bottom:1px solid var(--hair)}
.stat{position:relative;padding:14px 16px 14px 0;display:flex;flex-direction:column;gap:2px;min-width:0}
.stat+.stat{padding-left:16px;border-left:1px solid var(--hair)}
.label{font-size:11.5px;color:var(--muted);letter-spacing:.02em}
.value{font-size:20px;font-weight:600;letter-spacing:-.01em;line-height:1.25;white-space:nowrap}
.value .sym{letter-spacing:0}
.value .sep{color:var(--zero);font-weight:400;margin:0 5px}
.delta{font-size:13px;font-weight:550}
.sub{font-size:12px;color:var(--muted)}
.spark{position:absolute;right:16px;top:16px;overflow:visible}
.spark path{fill:none;stroke:var(--muted);stroke-width:1.5;stroke-linejoin:round;stroke-linecap:round}
.spark.up path{stroke:var(--gain-bar)}.spark.down path{stroke:var(--loss-bar)}
.spark circle{fill:var(--text)}
.spark .base{stroke:var(--zero);stroke-width:1;stroke-dasharray:2 2.5}
.adbar{display:flex;gap:2px;height:4px;margin:7px 0 4px;border-radius:2px;background:var(--hair);overflow:hidden}
.adbar .a{background:var(--gain-bar);border-radius:2px}.adbar .d{background:var(--loss-bar);border-radius:2px;margin-left:auto}

h2{margin:0;font-size:13px;font-weight:600;letter-spacing:.01em}
.sechead{display:flex;align-items:baseline;justify-content:space-between;gap:12px;margin:28px 0 10px}
.note{margin:0;font-size:12px;color:var(--muted)}
.count{color:var(--muted);font-weight:500;margin-left:4px}

.scols{display:grid;grid-template-columns:1fr 1fr;gap:0 40px}
h3{margin:0 0 4px;font-size:11.5px;font-weight:500;color:var(--muted);letter-spacing:.02em}
.srows{list-style:none;margin:0;padding:0}
.srows li.none{display:block;color:var(--muted);font-size:12.5px}
.srows li{display:grid;grid-template-columns:minmax(0,9.5em) 1fr 4.6em;align-items:center;gap:12px;height:28px;font-size:13px}
.sname{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.track{position:relative;height:14px}
/* zero line on the inner edge: gainers grow right from the left edge, losers grow left from the right edge */
.track::before{content:"";position:absolute;top:0;bottom:0;width:1px;background:var(--zero)}
.gainers .track::before{left:0}.losers .track::before{right:0}
.bar{position:absolute;top:4px;height:6px;width:calc(var(--f) * (100% - 2px))}
.bar.up,.bar.flat{left:2px;background:var(--gain-bar);border-radius:0 3px 3px 0}
.bar.down{right:2px;background:var(--loss-bar);border-radius:3px 0 0 3px}
.sval{text-align:right;font-weight:550}

.tablewrap{border-top:1px solid var(--hair)}
table{width:100%;border-collapse:separate;border-spacing:0;font-size:13.5px}
th,td{padding:0 12px;height:34px;text-align:left;white-space:nowrap;border-bottom:1px solid var(--hair)}
thead th{position:sticky;top:0;z-index:2;background:var(--bg);height:36px;padding:0;font-size:12px;font-weight:500;color:var(--muted)}
thead th button{all:unset;box-sizing:border-box;display:flex;align-items:center;gap:5px;width:100%;height:100%;padding:0 12px;cursor:pointer}
thead th.c-num button{justify-content:flex-end}
thead th button:hover{color:var(--text)}
thead th button:focus-visible{outline:2px solid var(--accent);outline-offset:-2px;border-radius:4px}
thead th[aria-sort]{color:var(--text);box-shadow:inset 0 -2px 0 var(--accent)}
.ind{width:8px;font-size:9px;color:var(--accent)}
th[aria-sort="descending"] .ind::before{content:"\\25BC"}
th[aria-sort="ascending"] .ind::before{content:"\\25B2"}
thead th.c-num .ind{order:-1}
tbody th{font-weight:600;letter-spacing:.01em}
tbody tr:hover>*{background:var(--hover)}
tbody tr:hover>th{box-shadow:inset 2px 0 0 var(--accent)}
.c-num{text-align:right}
.c-name{max-width:240px;overflow:hidden;text-overflow:ellipsis;color:var(--muted)}
td.up,td.down{font-weight:550}
.rsi.ob{color:var(--loss);font-weight:550}.rsi.os{color:var(--gain);font-weight:550}
.dq{color:var(--muted);font-weight:400;margin-left:2px;cursor:help}
.dqnotes{list-style:none;margin:10px 0 0;padding:0;font-size:12px;color:var(--muted)}
.dqm{display:inline-block;width:1em}

footer{margin-top:36px;padding-top:16px;padding-bottom:40px;border-top:1px solid var(--hair);font-size:12px;color:var(--muted)}
footer p{margin:0 0 6px;max-width:70ch}

@media (max-width:860px){
  .strip{grid-template-columns:1fr 1fr}
  .stat:nth-child(3){padding-left:0;border-left:0}
  .stat:nth-child(n+3){border-top:1px solid var(--hair)}
  .scols{grid-template-columns:1fr}
  .scol.losers{margin-top:14px}
}
@media (max-width:760px){
  .tablewrap{overflow-x:auto;overscroll-behavior-x:contain}
  table{width:auto;min-width:100%}
  thead th.c-sym{left:0;z-index:3;box-shadow:1px 0 0 var(--hair),inset 0 -1px 0 var(--hair)}
  tbody th{position:sticky;left:0;z-index:1;background:var(--bg);box-shadow:1px 0 0 var(--hair)}
  tbody tr:hover>th{box-shadow:inset 2px 0 0 var(--accent),1px 0 0 var(--hair)}
  .c-name{max-width:150px}
}
@media (max-width:480px){
  .top,main,footer{padding-left:14px;padding-right:14px}
  .uni{display:none}
  .wk{font-size:26px}.rng{font-size:15px}
  .stat{padding:12px 10px 12px 0}.stat+.stat{padding-left:12px}
  .stat:nth-child(3){padding-left:0}
  .value{font-size:17px}
  .spark{display:none}
  .srows li{grid-template-columns:minmax(0,9.6em) 1fr 4.4em;gap:10px}
  .gen{flex-basis:100%}.meta .gen::before{display:none}
  .sechead .note{display:none}
  th,td{padding:0 9px}thead th button{padding:0 9px}
}
@media (forced-colors:active){.bar,.adbar span{forced-color-adjust:none;background:CanvasText}}
@media print{.picker,.note{display:none}.tablewrap{overflow:visible}}
"""

JS = r"""
(function(){
var t=document.getElementById('cons');
if(t){
  var tb=t.tBodies[0],ths=[].slice.call(t.tHead.rows[0].cells),st=document.getElementById('sort-status');
  [].forEach.call(tb.rows,function(r,i){r._i=i});
  ths.forEach(function(th,col){
    var b=th.querySelector('button');
    b.addEventListener('click',function(){
      var text=th.dataset.type==='text',cur=th.getAttribute('aria-sort');
      var dir=cur==='descending'?'ascending':cur==='ascending'?'descending':(text?'ascending':'descending');
      ths.forEach(function(h){h.removeAttribute('aria-sort')});
      th.setAttribute('aria-sort',dir);
      var s=dir==='ascending'?1:-1,rows=[].slice.call(tb.rows);
      rows.sort(function(a,b){
        var x=a.cells[col].dataset.v,y=b.cells[col].dataset.v;
        if(x===''||y===''){return x===y?a._i-b._i:(x===''?1:-1)}
        var c=text?x.localeCompare(y,'en-IN'):x-y;
        return c?c*s:a._i-b._i;
      });
      var f=document.createDocumentFragment();rows.forEach(function(r){f.appendChild(r)});tb.appendChild(f);
      st.textContent='Sorted by '+b.textContent+', '+dir;
    });
  });
}
var d=document.querySelector('.picker details');
if(d){
  document.addEventListener('click',function(ev){if(d.open&&!d.contains(ev.target))d.open=false});
  document.addEventListener('keydown',function(ev){if(ev.key==='Escape'&&d.open){d.open=false;d.querySelector('summary').focus()}});
  d.addEventListener('toggle',function(){if(d.open){var c=d.querySelector('[aria-current]');if(c)c.scrollIntoView({block:'nearest'})}});
}
})();
"""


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
    data_dir, out = Path(data_dir), Path(out)
    weeks = load_weeks(data_dir)
    if not weeks:
        raise SystemExit(f"no snapshots in {data_dir / 'weekly'}; run `python -m pipeline.compute` first")
    labels = load_sector_labels(universe_path)
    if out.exists():
        shutil.rmtree(out)
    written = []
    for w in weeks:
        snap = json.loads((data_dir / w["file"]).read_text(encoding="utf-8"))
        html = render_page(snap, weeks, labels)
        target = out / "w" / w["id"] / "index.html"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(html, encoding="utf-8")
        written.append(target)
        if w is weeks[0]:
            (out / "index.html").write_text(html, encoding="utf-8")
            written.append(out / "index.html")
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
    size = (args.out / "index.html").stat().st_size
    print(f"rendered {len(pages)} pages into {args.out} (index.html {size / 1024:.0f} KiB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
