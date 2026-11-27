"""Stage 1: bring every symbol's CSV cache up to the latest NSE session.

    python -m pipeline.fetch            # whole universe
    python -m pipeline.fetch -v         # with per-batch logging

Cold run: HISTORY_YEARS of daily bars per symbol. Warm run: re-fetch from a
few bars before the cached end (OVERLAP_BARS) and append. The overlap lets us
(a) overwrite a provisional last bar and (b) detect retroactive split/bonus
adjustments, which trigger a full rebuild of that symbol's cache.

Writes data/cache/<SYMBOL>.csv and data/cache/fetch_report.json, and exits
non-zero if more than MAX_FAILURE_RATIO of constituents could not be fetched.
The report deliberately carries no wall-clock timestamp, so a run that changes
no data produces no diff.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from types import ModuleType
from typing import Any, Callable

import pandas as pd

from . import source as default_source
from .cache import cache_path, merge, needs_rebuild, read_cache, write_cache
from .config import CACHE_DIR, HISTORY_YEARS, MAX_FAILURE_RATIO, UNIVERSE_PATH, Instrument, Universe, load_universe

log = logging.getLogger("pipeline.fetch")

IST = timezone(timedelta(hours=5, minutes=30))
OVERLAP_BARS = 5
BATCH_SIZE = 50
RETRIES = 3
BACKOFF_SECONDS = 2.0
# Before this IST time, a bar dated "today" may be provisional and is dropped.
SESSION_SETTLED = dtime(16, 30)


class FetchFailed(RuntimeError):
    pass


@dataclass
class SymbolOutcome:
    status: str  # created | updated | rebuilt | up_to_date | stale | failed
    bars: int = 0
    first: str | None = None
    last: str | None = None
    error: str | None = None


@dataclass
class FetchReport:
    universe: str
    last_session: str
    benchmark: SymbolOutcome
    symbols: dict[str, SymbolOutcome] = field(default_factory=dict)

    @property
    def failed(self) -> list[str]:
        return [s for s, o in self.symbols.items() if o.status == "failed"]

    def counts(self) -> dict[str, int]:
        c: dict[str, int] = defaultdict(int)
        for o in self.symbols.values():
            c[o.status] += 1
        return dict(sorted(c.items()))

    def to_json(self) -> dict[str, Any]:
        def od(o: SymbolOutcome) -> dict[str, Any]:
            return {k: v for k, v in o.__dict__.items() if v is not None}

        return {
            "universe": self.universe,
            "last_session": self.last_session,
            "counts": self.counts(),
            "benchmark": od(self.benchmark),
            "symbols": {s: od(o) for s, o in self.symbols.items()},
        }


def with_retry(fn: Callable[[], Any], *, retries: int, backoff: float,
               sleep: Callable[[float], None], what: str, retry_if_empty: bool = False):
    """Call fn with exponential backoff. Empty DataFrames optionally count as failures."""
    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            result = fn()
            empty = isinstance(result, pd.DataFrame) and result.empty
            if not (retry_if_empty and empty) or attempt == retries - 1:
                return result
            log.debug("%s: empty result, retrying (attempt %d)", what, attempt + 1)
        except Exception as exc:  # network / provider errors
            last_exc = exc
            log.warning("%s: %s (attempt %d/%d)", what, exc, attempt + 1, retries)
            if attempt == retries - 1:
                raise
        sleep(backoff * (2 ** attempt))
    raise RuntimeError(f"{what}: retries exhausted") from last_exc  # unreachable


class Fetcher:
    def __init__(self, universe: Universe, cache_dir: Path = CACHE_DIR,
                 source: ModuleType | Any = default_source, now: datetime | None = None,
                 batch_size: int = BATCH_SIZE, retries: int = RETRIES,
                 backoff: float = BACKOFF_SECONDS, sleep: Callable[[float], None] = time.sleep):
        self.u = universe
        self.cache_dir = Path(cache_dir)
        self.src = source
        self.now = (now or datetime.now(IST)).astimezone(IST)
        self.batch_size = batch_size
        self.retry_kw = dict(retries=retries, backoff=backoff, sleep=sleep)

    # ---- helpers -------------------------------------------------------
    def ticker(self, inst: Instrument) -> str:
        return inst.source_ticker or self.src.source_ticker(inst.symbol)

    def trim(self, df: pd.DataFrame) -> pd.DataFrame:
        """Drop bars from the future, and today's bar if the session hasn't settled."""
        today = pd.Timestamp(self.now.date())
        if self.now.time() < SESSION_SETTLED:
            return df[df.index < today]
        return df[df.index <= today]

    @staticmethod
    def start_for(cached: pd.DataFrame) -> date | None:
        if cached.empty:
            return None
        return cached.index[max(0, len(cached) - OVERLAP_BARS)].date()

    def fetch_one(self, inst: Instrument, start: date | None, retry_if_empty=True) -> pd.DataFrame:
        t = self.ticker(inst)
        df = with_retry(lambda: self.src.fetch_history(t, start=start, years=HISTORY_YEARS),
                        what=t, retry_if_empty=retry_if_empty, **self.retry_kw)
        return self.trim(df)

    def resolve(self, inst: Instrument, cached: pd.DataFrame, fresh: pd.DataFrame,
                last_session: pd.Timestamp | None) -> SymbolOutcome:
        """Merge fresh bars into the cache (rebuilding on adjustment) and write it."""
        path = cache_path(self.cache_dir, inst.cache_name)
        if fresh.empty:
            return SymbolOutcome("failed", error="no data returned by source")
        status = "created" if cached.empty else "updated"
        if not cached.empty and needs_rebuild(cached, fresh):
            log.info("%s: overlapping closes changed (split/bonus?); rebuilding cache", inst.symbol)
            fresh = self.fetch_one(inst, None)
            if fresh.empty:
                return SymbolOutcome("failed", error="rebuild after adjustment returned no data")
            cached, status = cached.iloc[0:0], "rebuilt"
        merged = merge(cached, fresh)
        write_cache(path, merged)
        if last_session is not None and merged.index[-1] < last_session:
            status = "stale"
        return SymbolOutcome(status, len(merged), merged.index[0].strftime("%Y-%m-%d"),
                             merged.index[-1].strftime("%Y-%m-%d"))

    # ---- stages --------------------------------------------------------
    def fetch_benchmark(self) -> tuple[SymbolOutcome, pd.Timestamp]:
        b = self.u.benchmark
        cached = read_cache(cache_path(self.cache_dir, b.cache_name))
        try:
            fresh = self.fetch_one(b, self.start_for(cached))
        except Exception as exc:
            raise FetchFailed(f"benchmark {b.symbol} could not be fetched: {exc}") from exc
        outcome = self.resolve(b, cached, fresh, None)
        if outcome.status == "failed":
            if cached.empty:
                raise FetchFailed(f"benchmark {b.symbol}: {outcome.error}")
            # Nothing new (e.g. run on a holiday) but we have history: still usable.
            outcome = SymbolOutcome("up_to_date", len(cached), cached.index[0].strftime("%Y-%m-%d"),
                                    cached.index[-1].strftime("%Y-%m-%d"))
        return outcome, pd.Timestamp(outcome.last)

    def run(self) -> FetchReport:
        t0 = time.monotonic()
        b_outcome, last_session = self.fetch_benchmark()
        log.info("latest NSE session per %s: %s", self.u.benchmark.symbol, last_session.date())
        report = FetchReport(self.u.name, last_session.strftime("%Y-%m-%d"), b_outcome)

        # Plan: which symbols need fetching, from which start date.
        groups: dict[date | None, list[tuple[Instrument, pd.DataFrame]]] = defaultdict(list)
        for inst in self.u.constituents:
            cached = read_cache(cache_path(self.cache_dir, inst.cache_name))
            if not cached.empty and cached.index[-1] >= last_session:
                report.symbols[inst.symbol] = SymbolOutcome(
                    "up_to_date", len(cached), cached.index[0].strftime("%Y-%m-%d"),
                    cached.index[-1].strftime("%Y-%m-%d"))
                continue
            groups[self.start_for(cached)].append((inst, cached))

        # Batched download; anything that comes back empty gets an individual retry.
        retry_queue: list[tuple[Instrument, pd.DataFrame, date | None]] = []
        for start, items in groups.items():
            for i in range(0, len(items), self.batch_size):
                chunk = items[i:i + self.batch_size]
                tickers = [self.ticker(inst) for inst, _ in chunk]
                log.info("batch of %d from %s", len(chunk), start or f"{HISTORY_YEARS}y ago")
                try:
                    frames = with_retry(
                        lambda: self.src.fetch_history_batch(tickers, start=start, years=HISTORY_YEARS),
                        what=f"batch[{tickers[0]}..]", **self.retry_kw)
                except Exception:
                    frames = {}
                for inst, cached in chunk:
                    fresh = self.trim(frames.get(self.ticker(inst), pd.DataFrame()))
                    if fresh.empty:
                        retry_queue.append((inst, cached, start))
                    else:
                        report.symbols[inst.symbol] = self.resolve(inst, cached, fresh, last_session)

        for inst, cached, start in retry_queue:
            try:
                fresh = self.fetch_one(inst, start)
                report.symbols[inst.symbol] = self.resolve(inst, cached, fresh, last_session)
            except Exception as exc:
                report.symbols[inst.symbol] = SymbolOutcome("failed", error=str(exc)[:200])
            if report.symbols[inst.symbol].status == "failed" and not cached.empty:
                # Source returned nothing but we hold history: keep it, flag as stale.
                report.symbols[inst.symbol] = SymbolOutcome(
                    "stale", len(cached), cached.index[0].strftime("%Y-%m-%d"),
                    cached.index[-1].strftime("%Y-%m-%d"), error=report.symbols[inst.symbol].error)

        # Keep universe order in the report.
        report.symbols = {i.symbol: report.symbols[i.symbol] for i in self.u.constituents}
        log.info("fetch finished in %.1fs: %s", time.monotonic() - t0, report.counts())
        return report


def write_report(report: FetchReport, cache_dir: Path) -> Path:
    path = Path(cache_dir) / "fetch_report.json"
    path.write_text(json.dumps(report.to_json(), indent=2) + "\n")
    return path


def check_failures(report: FetchReport, max_ratio: float = MAX_FAILURE_RATIO) -> None:
    failed = report.failed
    n = len(report.symbols)
    if n and len(failed) / n > max_ratio:
        raise FetchFailed(
            f"{len(failed)}/{n} symbols failed ({len(failed) / n:.0%} > {max_ratio:.0%}): "
            + ", ".join(failed[:20]) + (" ..." if len(failed) > 20 else ""))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--universe", type=Path, default=UNIVERSE_PATH)
    ap.add_argument("--cache-dir", type=Path, default=CACHE_DIR)
    ap.add_argument("--batch-size", type=int, default=BATCH_SIZE)
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(levelname)s %(message)s")
    if not args.verbose:
        logging.getLogger("yfinance").setLevel(logging.CRITICAL)

    try:
        report = Fetcher(load_universe(args.universe), args.cache_dir,
                         batch_size=args.batch_size).run()
        write_report(report, args.cache_dir)
        for sym, o in report.symbols.items():
            if o.status in ("failed", "stale"):
                log.warning("%-12s %-6s %s", sym, o.status, o.error or f"last bar {o.last}")
        check_failures(report)
    except FetchFailed as exc:
        log.error("FETCH FAILED: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
