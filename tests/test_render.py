"""Static page rendering: en-IN formatting, markup guarantees, site build."""
from __future__ import annotations

import copy
import json
from html.parser import HTMLParser
from pathlib import Path

import pytest

from pipeline import render as R

ROOT = Path(__file__).resolve().parent.parent
LATEST = ROOT / "data" / "latest.json"


# --- formatting ---------------------------------------------------------------

@pytest.mark.parametrize("n,out", [
    (0, "0"), (999, "999"), (1000, "1,000"), (99999, "99,999"), (100000, "1,00,000"),
    (12345678, "1,23,45,678"), (1234567890, "1,23,45,67,890"), (-123456, "1,23,456"),
])
def test_indian_grouping(n, out):
    assert R.group_in(n) == out


def test_numbers_percent_currency():
    assert R.fmt_num(25607.2) == "25,607.20"
    assert R.fmt_num(123456.789) == "1,23,456.79"
    assert R.fmt_num(-193.4, signed=True) == "−193.40"           # true minus sign
    assert R.fmt_num(5.1, signed=True) == "+5.10"
    assert R.fmt_num(-0.001) == "0.00"                                # no "-0.00"
    assert R.fmt_pct(-0.75) == "−0.75%" and R.fmt_pct(0) == "0.00%"
    assert R.fmt_pct(None) == "—"
    assert R.fmt_inr(1382.6) == "₹1,382.60"
    assert R.fmt_inr(123456.7) == "₹1,23,456.70"
    assert R.fmt_inr(-5) == "−₹5.00"


@pytest.mark.parametrize("v,out", [
    (66374040, "6.64"), (10_000_000, "1.00"), (4_469_000, "0.45"), (207_312_345_678, "20,731.23"),
    (50_000, "0.01"), (49_999, "<0.01"), (0, "0.00"), (None, "—"),
])
def test_volume_always_crore(v, out):
    assert R.fmt_volume_cr(v) == out


def test_volume_column_has_one_unit(snap):
    html = R.render_page(snap, weeks_for(snap))
    assert "Volume (Cr)" in html
    cells = [seg.split(">", 1)[1].split("<", 1)[0] for seg in html.split('class="c-num c-vol" data-v=')[1:]]
    assert len(cells) == len(snap["constituents"])
    assert not any(" L" in c or " Cr" in c for c in cells)


def _pcts(block: str) -> list[float]:
    vals = []
    for seg in block.split('class="sval ')[1:]:
        txt = seg.split(">", 1)[1].split("%", 1)[0]
        vals.append(float(txt.replace("−", "-").replace("+", "")))
    return vals


def test_sectors_split_gainers_left_losers_right(snap):
    html = R.render_page(snap, weeks_for(snap))
    gain_block = html.split('class="scol gainers"')[1].split('class="scol losers"')[0]
    loss_block = html.split('class="scol losers"')[1].split("</section>")[0]
    gv, lv = _pcts(gain_block), _pcts(loss_block)
    assert all(v >= 0 for v in gv) and gv == sorted(gv, reverse=True)
    assert all(v < 0 for v in lv) and lv == sorted(lv)  # biggest fall first
    assert len(gv) + len(lv) == len(snap["sectors"])


def test_date_ranges():
    assert R.fmt_range("2026-11-23", "2026-11-27") == "23–27 Nov 2026"
    assert R.fmt_range("2026-09-28", "2026-10-01") == "28 Sep – 1 Oct 2026"
    assert R.fmt_range("2025-12-29", "2026-01-02") == "29 Dec 2025 – 2 Jan 2026"
    assert R.fmt_generated("2026-11-28T07:02:11+05:30") == "28 Nov 2026, 07:02 IST"


def test_rsi_and_direction_classes():
    assert R.rsi_class(70) == "ob" and R.rsi_class(69.99) == ""
    assert R.rsi_class(30) == "os" and R.rsi_class(30.01) == ""
    assert R.rsi_class(None) == "na"
    assert R.direction(0.004) == "flat" and R.direction(0.005) == "up" and R.direction(-1) == "down"


# --- markup -------------------------------------------------------------------

class Collector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags: list[tuple[str, dict]] = []
        self.text: list[str] = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def handle_data(self, data):
        self.text.append(data)


def parse(html: str) -> Collector:
    c = Collector()
    c.feed(html)
    return c


@pytest.fixture(scope="module")
def snap():
    return json.loads(LATEST.read_text(encoding="utf-8"))


def weeks_for(s):
    return [{"id": s["week"]["id"], "start": s["week"]["start"], "end": s["week"]["end"],
             "file": f"weekly/{s['week']['id']}.json"}]


def test_table_semantics(snap):
    c = parse(R.render_page(snap, weeks_for(snap)))
    col = [a for t, a in c.tags if t == "th" and a.get("scope") == "col"]
    row = [a for t, a in c.tags if t == "th" and a.get("scope") == "row"]
    assert len(col) == len(R.COLUMNS) == 7
    assert len(row) == len(snap["constituents"])
    assert [a.get("aria-sort") for a in col].count("descending") == 1
    assert sum(1 for t, a in c.tags if t == "button" and a.get("type") == "button") >= 7
    assert any(t == "caption" for t, _ in c.tags)


def test_default_order_is_week_change_desc_and_no_raw_nulls(snap):
    html = R.render_page(snap, weeks_for(snap))
    rows = [a for t, a in parse(html).tags if t == "th" and a.get("scope") == "row"]
    expected = sorted(snap["constituents"], key=lambda r: (-(r["week_change_pct"] or 0), r["symbol"]))
    assert [a["data-v"] for a in rows] == [r["symbol"] for r in expected]
    body = html.split("<body>", 1)[1]
    for bad in (">None<", ">nan<", "NaN", "undefined"):
        assert bad not in body


def test_escaping_and_degraded_rows(snap):
    s = copy.deepcopy(snap)
    r0, r1 = s["constituents"][0], s["constituents"][1]
    r0.update(name="M&M <Test>", status="insufficient_history", pct_vs_dma_200=None, dma_200=None)
    r1.update(status="stale", week_change_pct=None, rsi_7=None, volume_week=None, pct_vs_dma_200=None)
    s["data_quality"] = {"insufficient_history": [r0["symbol"]], "stale": [r1["symbol"]], "missing": []}
    html = R.render_page(s, weeks_for(s))
    assert "M&amp;M &lt;Test&gt;" in html and "<Test>" not in html
    assert "†</sup>" in html and "‡</sup>" in html
    assert 'data-v=""' in html  # blanks sort last, rendered as an em dash
    assert "Under 200 sessions of history" in html


def test_rsi_colouring_in_cells(snap):
    s = copy.deepcopy(snap)
    s["constituents"][0]["rsi_7"] = 75.0
    s["constituents"][1]["rsi_7"] = 25.0
    html = R.render_page(s, weeks_for(s))
    assert 'class="c-num rsi ob"' in html and 'class="c-num rsi os"' in html


def test_build_site(tmp_path, built_data):
    out = tmp_path / "site"
    pages = R.build(built_data, out)
    weeks = R.load_weeks(built_data)
    assert (out / "index.html").exists()
    for w in weeks:
        assert (out / "w" / w["id"] / "index.html").exists()
        assert (out / "data" / "weekly" / f"{w['id']}.json").exists()
    stock_pages = [p for p in pages if "/s/" in p.as_posix()]
    assert len(pages) - len(stock_pages) == len(weeks) + 1
    latest_html = (out / "index.html").read_text()
    assert '<link rel="canonical" href="/">' in latest_html
    older = (out / "w" / weeks[-1]["id"] / "index.html").read_text()
    assert f'href="/w/{weeks[-1]["id"]}/"' in older and 'aria-current="page"' in older
    assert '<span class="arrow" aria-hidden="true">‹</span>' in older  # oldest: no "previous"
