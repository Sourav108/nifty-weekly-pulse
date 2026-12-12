# CLAUDE.md

Notes for AI sessions working in this repo. README.md covers the same ground for humans.

## What this is

A weekly NSE market snapshot. The pipeline is **fetch → compute → render**, and each
stage is a module with a CLI that reads only the previous stage's files. A GitHub Action
(`.github/workflows/weekly.yml`, Saturday 07:00 IST, backup 12:17 IST) runs the pipeline and commits `data/`
and `site/`. Vercel serves `site/` as static files and has no build step.

## Commands

```bash
.venv/bin/pytest -q                         # offline; run after any change
.venv/bin/python -m pipeline.fetch [-v]     # network (Yahoo); delta-only once cached
.venv/bin/python -m pipeline.compute [--as-of YYYY-MM-DD | --backfill N]
.venv/bin/python -m pipeline.render         # data/ -> site/
python3 -m http.server -d site 8000         # preview
```

## Layout

- `config/universe.json`: the only place symbols live: `{name, benchmark, sector_labels?, constituents[{symbol,name,sector,source_ticker?}]}`. Regenerate it from an NSE CSV with `python -m pipeline.universe_from_csv`.
- `pipeline/config.py`: paths, `load_universe`, `Instrument.cache_name` (`M&M` → `M_M.csv`), plus `HISTORY_YEARS=3` and `MAX_FAILURE_RATIO=0.10`.
- `pipeline/source.py`: **the only vendor-specific file** (yfinance). Contract: `fetch_history(ticker, start, years)` and `fetch_history_batch(tickers, start, years)` return normalised OHLCV frames; an unknown ticker gives an empty frame. Also `drop_phantom_bars`.
- `pipeline/cache.py`: per-symbol CSV I/O, `merge` (fresh bar wins on overlap), `needs_rebuild` (>2% change in overlapping closes means a split, so refetch everything).
- `pipeline/fetch.py`: `Fetcher` sets the latest session from the benchmark, skips up-to-date symbols, batches by start date, retries empties one by one with backoff, and writes `fetch_report.json` (no timestamp, so unchanged runs give no diff).
- `pipeline/indicators.py`: **all maths**, as pure Series functions.
- `pipeline/compute.py`: builds snapshot JSON (schema v1); `_write_if_changed` ignores `generated_at`.
- `pipeline/render.py`: **standard library only** (no pandas). en-IN formatters, the weekly page (`/` and `/w/<id>/`), the shared page shell, hashed assets, and `build()`.
- `pipeline/summary.py`: latest snapshot as Markdown for the Action's job summary. Stdlib only.
- `pipeline/stock_page.py`: stock pages (`/s/<SYMBOL>/`, URL-quoted): chart geometry (`chart_model`), SVG, key stats. Also stdlib only.
- `pipeline/assets/site.css`, `pipeline/assets/app.js`: shared by every page, copied to `site/assets/<name>.<sha10>.<ext>`. `app.js` handles table sort, row click, the week menu, and chart redraw and crosshair. Its `/*<chart-core>*/ … /*</chart-core>*/` block must stay DOM-free; the parity test runs it in Node.
- `data/symbols/<cache_name>.json`: **gitignored, never commit it.** Per-stock 3-year series regenerated from `data/cache/` by every `compute` run (`write_symbol_series`); `render` exits if it's missing or older than `latest.json`. Tests use the `built_data` fixture (`tests/conftest.py`), never the working copy's `data/symbols/`. Written (delta-encoded dates; indicator arrays as `{start, values}`).
- `tests/`: `test_fetch.py` (FakeSource, no network), `test_indicators.py`, `test_compute.py`, `test_movers.py` (synthetic closes), `test_render.py`, `test_stock_page.py` (needs `node` for the JS parity test, otherwise skipped); plus `fixtures/talib_reliance.csv` and the script that generates it.

## Invariants: keep these true

1. **Never hardcode the universe or its size.** Everything comes from `universe.json`. It must work at about 500 symbols.
2. **Vendor code stays in `source.py`.** Swapping providers means reimplementing `fetch_history` / `fetch_history_batch` and `source_ticker`, and nothing else.
3. **Indicators are pure and return NaN when their look-back isn't met**, never a partial window. Short-history symbols degrade field by field (`status: insufficient_history`) and are never dropped.
4. **RSI and ATR are Wilder's** (SMA seed, then α = 1/n). Don't "simplify" to `ewm(span=n)` or a rolling mean: the StockCharts, TA-Lib and mutation tests in `test_indicators.py` will fail, and that's intended.
5. **Deterministic outputs.** Fetch report, snapshots (except `generated_at`, which is ignored when comparing) and rendered HTML must be byte-identical when the data hasn't changed. The Action relies on this to skip empty commits: the backup cron repeats the whole run, and it commits only if something outside `data/cache/` changed.
6. **Fail loudly.** More than 10% failed symbols in fetch, or more than 10% without a weekly change in compute, exits 1, so nothing is committed.
7. **`site/` is generated and committed.** Edit `pipeline/render.py`, never `site/` directly. Re-render, run the tests, then commit both. `tests/test_clean_build.py` fails if the committed `site/` differs from a rebuild of a clean checkout.
8. **No client-side data fetch** on any page. Tables are rendered server-side in their default order (week % descending), and the JS only reorders existing rows and closes the picker.
9. Week = Mon–Fri, labelled by its Friday (`W-FRI`). A holiday Friday means the week's final session is Thursday. Snapshot ids are ISO weeks (`2026-W48`).
10. **Chart geometry has two implementations that must stay identical.** Functions marked `# [JS]` in `stock_page.py` have twins in `app.js`, with the same float operations and the same `floor(x*10+0.5)` rounding. Change both together; `test_js_chart_model_matches_python_exactly` fails on any drift.
11. **Tests never assert a literal week, date, price or level against committed data** (`data/latest.json`, `data/cache/`): it changes every week. Derive the expected value from the same data, or use synthetic bars with fixed dates.
12. **A backfill rewrites published history** (splits since then are applied to old weeks). To add a field to past snapshots, add just that field.

## Conventions

- Prices are split-adjusted but not dividend-adjusted (`auto_adjust=False`), so `Close` is NSE's printed close.
- Times are IST (`fetch.IST`, fixed +05:30). Before 16:30 IST a bar dated today is treated as provisional and dropped.
- Rounding: prices, percentages and RSI to 2dp in JSON (`compute.ROUNDING`); the table shows RSI and DMA % to 1dp.
- Page formatting: en-IN grouping (`render.group_in`), a true minus sign (U+2212), ₹, volume always in crore. Gain/loss colours are validated for colour-blind separation and for contrast, so check contrast before changing them.
- Colours: green for gains, red for losses. RSI ≥ 70 is red text, ≤ 30 green text. The accent (indigo) is only for focus, sort, brand and the current week.

## Known issues

See the README's "Known issues": the TMPV demerger is unadjusted in Yahoo data, Yahoo emits placeholder bars, the table header isn't sticky on phones, the ATR seed differs from StockCharts, the cron can start late, stock pages show current data only, and repo growth from committing `site/` and `data/symbols/` matters at 500 symbols.
