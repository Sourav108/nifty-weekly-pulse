# Nifty Weekly Pulse

A weekly snapshot of the Nifty 50 (or any NSE universe you configure): weekly
change, biggest movers, RSI, distance from the 200-day average, volume and
sector moves, published as a static page. A GitHub Action refreshes it every
Saturday, and Vercel serves what the Action commits.

## How it works

Four steps run in order. Each reads only the files the previous one wrote, so any step can be rerun on its own.

1. **Fetch** (`pipeline/fetch.py`) downloads daily prices from Yahoo Finance for every symbol in `config/universe.json`. The first run takes 3 years; later runs take only the new days plus a 5-day overlap, which picks up corrections and splits.
2. **Compute** (`pipeline/compute.py`, maths in `pipeline/indicators.py`) turns those prices into one snapshot for the week: index change, sectors, biggest movers, and a row per stock.
3. **Render** (`pipeline/render.py`, `pipeline/stock_page.py`) writes the snapshots out as plain HTML in `site/`.
4. **Commit** (`.github/workflows/weekly.yml`) pushes `data/` and `site/`. Vercel deploys the push.

**Data files**

| File | Holds | Committed |
|---|---|---|
| `data/cache/<SYMBOL>.csv` | Daily open, high, low, close and volume: the only input to compute | yes |
| `data/cache/fetch_report.json` | What the last fetch did for each symbol | yes |
| `data/weekly/<YYYY>-W<ww>.json` | The snapshot for one week | yes |
| `data/weekly/index.json` | The list of weeks, for the week picker | yes |
| `data/latest.json` | A copy of the newest snapshot. Changes every week. | yes |
| `data/symbols/<SYMBOL>.json` | 3-year chart series for the stock pages, rebuilt by every compute | no |

**Schedule**

The Action runs on Saturday at 01:30 UTC (07:00 IST), with a backup at 06:47 UTC (12:17 IST). GitHub often starts scheduled runs hours late and can drop them, so treat both as "some time on Saturday".

Both do the same work. If the first run succeeded, the backup finds no new prices, rebuilds identical files and commits nothing. If the first was late, dropped or failed, the backup publishes the week. If both are waiting at once they run one after the other, and the second starts from what the first pushed.

A commit happens only when a snapshot or a page changed. A change in `data/cache/` alone is ignored, because Yahoo sometimes fills in the index's volume hours later and nothing uses it.

**Tests**

`pytest` runs offline, and the Action runs it before fetching, so it sees the data committed by the previous run.

| File in `tests/` | Covers | Data |
|---|---|---|
| `test_indicators.py` | The maths, against published and TA-Lib values | fixed |
| `test_fetch.py` | Caching, retries, splits, failures | fake source |
| `test_compute.py`, `test_movers.py` | Snapshots; movers and 200 DMA crosses | synthetic, fixed dates |
| `test_render.py`, `test_stock_page.py` | Formatting, page structure, chart geometry | mostly committed data |
| `test_clean_build.py` | A fresh clone rebuilds `site/` byte for byte | committed data |

Committed data changes every week, so a test that reads it must take its expected values from it too. Never write a week, date or price into such a test.

## Run it locally

Python 3.12+ (CI uses 3.14).

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

.venv/bin/python -m pipeline.fetch            # cold run ≈ 10–20 s for 50 symbols; later runs fetch only the delta
.venv/bin/python -m pipeline.compute          # snapshot for the latest session's week
.venv/bin/python -m pipeline.render           # static site into site/
python3 -m http.server -d site 8000           # open http://localhost:8000

.venv/bin/pytest -q                           # all tests run offline
```

Useful options:

- `pipeline.fetch -v` logs each batch and retry; `--batch-size N` controls the request size (default 50).
- `pipeline.compute --as-of 2026-10-14` builds the week that contains that date.
- `pipeline.compute --backfill 26` builds the last 26 weeks, which is what fills the week picker.

`data/symbols/` (the stock-page series) is derived from `data/cache/` and is not committed. `compute` regenerates it on every run, and `render` refuses to run if it is missing or older than the latest snapshot. A fresh clone therefore needs `compute` before `render`. `tests/test_clean_build.py` checks that a clean checkout rebuilds the committed `site/` byte for byte.

Exit codes: `fetch` exits 1 if more than 10% of symbols fail or the benchmark
can't be fetched. `compute` exits 1 if more than 10% of symbols have no weekly
change. Either one fails the Action before anything gets committed.

## The site

- **`/`** shows the latest week, and **`/w/<YYYY-Www>/`** shows each past week (the week picker links to these). Each row in the constituents table links to that stock's page: the symbol is a real link, and clicking anywhere else on the row also opens it.
- **`/s/<SYMBOL>/`** is one page per constituent of the latest week, always showing current data. `M&M` is served at `/s/M%26M/`. Each page has:
  - a header with symbol, company, sector, latest close and week %;
  - a price chart of daily closes with the 50 DMA (indigo) and 200 DMA (amber, dashed), with 3M / 6M / 1Y / 3Y buttons;
  - an RSI 14 panel with reference lines at 70 and 30;
  - volume bars, green on up days and red on down days;
  - key stats: RSI 7 and 14, % vs 50 and 200 DMA, 52-week high and low, ATR %, and week volume vs the 10-week average;
  - a back link to the weekly page.
- **`/assets/site.<hash>.css`** and **`/assets/app.<hash>.js`** are shared by every page. Their names change whenever their content does, so they can be cached forever.

How the charts work: hand-rolled inline SVG, no chart library. `pipeline/stock_page.py` draws the default 1Y range at build time, so the page is complete without JavaScript and nothing shifts on load. The full 3-year series is embedded in the page as JSON (nothing is fetched). `pipeline/assets/app.js` redraws other ranges and runs the hover crosshair: mouse, touch-drag, or keyboard (focus the chart, then use the arrows, Shift+arrows, Home/End and Esc). The JS geometry (`chartModel`) mirrors the Python geometry (`chart_model`) line for line, and `tests/test_stock_page.py` runs the JS in Node and checks that it produces exactly the same paths and labels as Python for every range. Lines stretch horizontally while axis labels and the tooltip are HTML, so text never distorts at any width.

Size at 50 stocks: the whole site is 4.3 MiB raw and 1.3 MiB gzipped. A stock page is ≈ 48 KiB raw and 19 KiB gzipped (≈ 27 KiB of that is the embedded 3-year series), and the shared CSS and JS are 8 KiB gzipped. At 500 stocks (measured with a synthetic 500-symbol universe): 39 MiB raw, 11 MiB gzipped, 557 files; the series export takes 1.3 s and the render 1.0 s.

## Extend or change the universe

Everything is driven by `config/universe.json`. No code assumes 50 symbols.

```json
{
  "name": "Nifty 50",
  "benchmark": { "symbol": "NIFTY50", "name": "Nifty 50", "source_ticker": "^NSEI" },
  "sector_labels": { "Fast Moving Consumer Goods": "FMCG" },
  "constituents": [
    { "symbol": "RELIANCE", "name": "Reliance Industries", "sector": "Oil Gas & Consumable Fuels" },
    { "symbol": "M&M", "name": "Mahindra & Mahindra", "sector": "Automobile and Auto Components",
      "source_ticker": "M&M.NS" }
  ]
}
```

- `symbol` is the NSE symbol. The Yahoo ticker defaults to `<symbol>.NS`, and the optional `source_ticker` overrides it.
- `sector` is used for the sector panel. `sector_labels` (optional) gives long sector names a short display label; the full name still appears in the tooltip.
- To switch to the Nifty 200 or 500, download the index's CSV from niftyindices.com and run:

  ```bash
  curl -sSLO https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv
  .venv/bin/python -m pipeline.universe_from_csv ind_nifty500list.csv --name "Nifty 500"
  .venv/bin/python -m pipeline.fetch                  # cold-fetches only the new symbols (≈ 2–3 min for 500)
  .venv/bin/python -m pipeline.compute --backfill 26  # optional: rebuild past weeks with the new universe
  .venv/bin/python -m pipeline.render
  ```

- For a market-cap cutoff (for example everything above ₹5,000 crore), generate the constituents list however you like and write the same JSON shape. Nothing else changes.

Scale, measured with a 500-symbol universe: the cold fetch takes ≈ 2–3 min in batches of 50, and a snapshot takes ≈ 4 s to compute. The page is 241 KiB (15 KiB gzipped), and sorting takes 13–22 ms on desktop and ≈ 60 ms on a 4×-throttled mobile CPU. That's fast enough that the table is neither virtualized nor paginated.

## Where each indicator is defined

The stock-page chart series (`data/symbols/*.json`) come from the same functions: `sma(close, 50/200)` and `rsi(close, 14)`, computed over the full cached history and then trimmed to the last 3 years (`compute.symbol_series`). The stats panel reads the latest snapshot row, so it always matches the table.

All maths lives in `pipeline/indicators.py`. Every function is pure (Series in, Series out) and returns NaN wherever its look-back isn't met, never a partial-window value. `pipeline/compute.py` only slices the series to the snapshot date and picks values out.

| Snapshot field | Function | Definition |
|---|---|---|
| `close` | (last bar) | The final session's close. That's Friday, or Thursday if Friday was a holiday. |
| `week_change_pct`, `week_change_pts` | `week_change_pct`, `week_change_points` | Final close of the Mon–Fri week vs the previous week's final close (`weekly_close` resamples to `W-FRI`). |
| `rsi_7`, `rsi_14` | `rsi(close, period)` | Wilder: the seed is the simple mean of the first *n* gains and losses, then `avg = (prev·(n−1) + x)/n`. |
| `dma_50`, `dma_200` | `sma(close, window)` | Simple mean of the last *n* sessions, today included. |
| `pct_vs_dma_50`, `pct_vs_dma_200` | `pct_change(close, dma)` | `(close − dma) / dma × 100`. Positive means above the average. |
| `high_52w`, `low_52w` | `high_52w(high)`, `low_52w(low)` | Max intraday high / min intraday low over the trailing 365 days. Blank until a full year of history exists. |
| `pct_from_high_52w`, `pct_from_low_52w` | `pct_change` | Distance of the close from each. |
| `volume_week` | `weekly_volume` | Total shares traded during the week. |
| `volume_vs_10w_avg` | `volume_vs_avg(volume, 10)` | This week's average *daily* volume ÷ the average daily volume of the previous 10 weeks. Per-session, so a 4-day holiday week doesn't read as quiet. |
| `atr_14`, `atr_14_pct` | `atr(high, low, close, 14)` | Wilder's ATR, seeded like TA-Lib (mean of TR₁…TR₁₄). `atr_14_pct` is ATR as a % of close. |
| breadth, sectors, top movers | `compute.breadth`, `sector_performance`, `movers` | Advance/decline uses the 2dp-rounded week %. Sector change is the equal-weighted mean. Movers are the top 5 each way. |
| `dma_200_cross`, `dma_200_crosses` | `week_sma_cross(close, 200)`, `compute.dma_200_crosses` | `above` or `below` if this week's final close is on the other side of its 200 DMA from last week's final close, each against that day's average. A cross that reverses within the week doesn't count. Blank without a 200 DMA in both weeks. |

Each row also carries a `status`:

- `ok`
- `insufficient_history`: fewer than 200 bars. The row is kept, and only the fields it can't compute are blank.
- `stale`: no session this week. Only the last close is shown.
- `missing`: no data at all.

How the indicators are verified (`tests/test_indicators.py`):

- RSI matches all 19 values of StockCharts ChartSchool's published worked example.
- RSI(7/14), ATR(14) and SMA(50/200) match TA-Lib 0.8.3 to within 1e-8 on a frozen real-data fixture (`tests/fixtures/talib_reliance.csv`; regenerate it with `make_talib_fixture.py`).
- There are hand-worked cases, with the arithmetic in comments.
- A test fails if the simple-average (Cutler) RSI or a plain-EWM RSI is substituted.

## Automation and deploy

The schedule and commit rule are described in [How it works](#how-it-works). The workflow can also be started by hand from the Actions tab. Any step that exits non-zero fails the job, so nothing is committed. The job summary shows the week's movers, or says that the run stopped before building a snapshot. Commits are made as `github-actions[bot]` with the default `GITHUB_TOKEN` (`contents: write`).

Vercel has no build step (`vercel.json`: empty `buildCommand`, `outputDirectory: "site"`) and serves the committed `site/` as static files. That's why `site/` is checked in.

### Connecting Vercel (one-time)

1. Sign in at vercel.com with GitHub and choose **Add New… → Project**.
2. Under **Import Git Repository**, grant the Vercel GitHub app access to `nifty-weekly-pulse` (private repos need explicit access), then **Import**.
3. **Framework Preset: Other**. Leave Root Directory as `./`. Build, output and install settings come from `vercel.json`, so leave the overrides off.
4. **Deploy**. Production deploys track `main`, so every weekly commit redeploys automatically.

## Known issues

- **TMPV demerger is unadjusted.** Yahoo didn't adjust Tata Motors' history for the October 2025 demerger. The cache shows a −40% step on 2025-10-14 (660.75 → 395.45). As of November 2026 that's outside both the 52-week and 200-DMA windows, so current figures are unaffected, but any backfill before about October 2026 is distorted for TMPV. The split detector in `pipeline/cache.py` (overlapping closes changing by more than 2%) can't catch this, because Yahoo never adjusted the old prices. Left as is on purpose; a fix would need a corporate-actions source.
- **Yahoo placeholder bars.** Yahoo emits flat (O=H=L=C), zero-volume bars on NSE holidays (e.g. 2026-01-15) and on real sessions it failed to capture (e.g. 2025-03-18 for 49 of the 50 stocks). `source.drop_phantom_bars` removes them. Each costs at most one session in a 200-session average.
- **ATR seed differs from StockCharts.** It follows TA-Lib's seed. The difference fades below 0.1% after about 95 bars; every symbol has about 740.
- **Sticky table header on phones.** Below 760px the table scrolls sideways inside its own box, and the page (not the box) scrolls vertically, so there's no nested scrollbar. CSS can't make the header stick to the window while its box scrolls sideways, so on phones only the Symbol column is sticky. The header is sticky on desktop.
- **Cron timing.** GitHub starts scheduled runs late (7–8 hours in the first two weeks) and can drop them; the backup cron makes a missed week less likely but can't rule it out. The fetch drops any bar dated "today" before 16:30 IST, so a late or manual run during market hours never caches a half-finished session.
- **yfinance is unofficial.** It can break or rate-limit without notice. Dependencies are pinned, and retries with backoff plus the 10% failure threshold make a bad run fail loudly instead of publishing a half-empty snapshot.
- **Stock pages show current data only.** Past weekly pages link to the same `/s/<SYMBOL>/` pages, which always show the latest data. A symbol that has left the universe has no stock page, so its row in old weeks isn't linked.
- **The 200 DMA starts late in the 3Y view.** The cache holds 3 years, and the first 200 sessions are the average's warm-up, so in the 3Y range the 200 DMA begins around late 2024.
- **Repository growth.** The Action commits `site/` every week; `data/symbols/` is gitignored and regenerated from `data/cache/` on every run. Each new week rewrites every stock page and every weekly page (all weekly pages list every week in the picker): about 3.5 MB of changed files a week at 50 stocks, and about 30 MB at 500. That's mostly single-line HTML that git delta-compresses poorly, so possibly a few hundred MB a year at 500. If you move to the Nifty 500, consider deploying `site/` from the Action with the Vercel CLI instead of committing it.
- **History pages after a universe change.** Past weeks keep the universe they were built with. Run `compute --backfill N` to rebuild them with the new one.
