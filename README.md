# Nifty Weekly Pulse

A weekly snapshot of the Nifty 50 (or any NSE universe you configure): weekly
change, RSI, distance from the 200-day average, volume and sector moves,
published as a fast static page. A GitHub Action refreshes it every Saturday
at 07:00 IST, and Vercel serves what the Action commits.

```
config/universe.json ──► pipeline.fetch ──► data/cache/*.csv          (3y daily OHLCV per symbol)
                                         └► data/cache/fetch_report.json
                         pipeline.compute ─► data/weekly/<YYYY>-W<ww>.json, data/weekly/index.json, data/latest.json
                         pipeline.render ──► site/  (index.html, w/<week>/index.html, data/…)  ──► Vercel (static)
```

Each stage is a plain Python module with a CLI, and each stage only reads the
previous stage's files, so you can rerun any one of them on its own.

| Stage | Module | Reads | Writes |
|---|---|---|---|
| 1. Fetch | `pipeline/fetch.py` (source: `pipeline/source.py`, cache: `pipeline/cache.py`) | `config/universe.json` | `data/cache/` |
| 2. Compute | `pipeline/compute.py` (maths: `pipeline/indicators.py`) | `data/cache/` | `data/weekly/`, `data/latest.json` |
| 3. Render | `pipeline/render.py` (standard library only) | `data/weekly/`, `config/universe.json` | `site/` |
| 4. Automate | `.github/workflows/weekly.yml` | — | commits `data/` and `site/` |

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

Exit codes: `fetch` exits 1 if more than 10% of symbols fail or the benchmark
can't be fetched. `compute` exits 1 if more than 10% of symbols have no weekly
change. Either one fails the Action before anything gets committed.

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

`.github/workflows/weekly.yml` runs on `cron: "30 1 * * 6"` (07:00 IST Saturday) and on manual dispatch:

1. tests → fetch → compute → render. Any non-zero exit fails the job, so nothing is committed.
2. `git add data site`. If there's no diff, it exits cleanly without committing.
3. Otherwise it commits as `github-actions[bot]` using the default `GITHUB_TOKEN` (`contents: write`) and pushes. Vercel's Git integration deploys the push.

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
- **Cron timing.** GitHub may start scheduled runs late under load. The fetch drops any bar dated "today" before 16:30 IST, so a late or manual run during market hours never caches a half-finished session.
- **yfinance is unofficial.** It can break or rate-limit without notice. Dependencies are pinned, and retries with backoff plus the 10% failure threshold make a bad run fail loudly instead of publishing a half-empty snapshot.
- **History pages after a universe change.** Past weeks keep the universe they were built with. Run `compute --backfill N` to rebuild them with the new one.
