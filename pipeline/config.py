"""Paths and universe loading. The universe file is the only place symbols live."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UNIVERSE_PATH = ROOT / "config" / "universe.json"
DATA_DIR = ROOT / "data"
CACHE_DIR = DATA_DIR / "cache"

HISTORY_YEARS = 3          # depth of the first (cold) fetch
MAX_FAILURE_RATIO = 0.10   # above this the whole job fails


@dataclass(frozen=True)
class Instrument:
    symbol: str            # NSE symbol, e.g. "M&M"; the key used everywhere
    name: str
    sector: str | None
    source_ticker: str | None = None  # optional per-symbol override for the data source

    @property
    def cache_name(self) -> str:
        """Filesystem-safe file stem: 'M&M' -> 'M_M'."""
        return re.sub(r"[^A-Za-z0-9-]", "_", self.symbol)


@dataclass(frozen=True)
class Universe:
    name: str
    benchmark: Instrument
    constituents: list[Instrument]


def load_universe(path: Path = UNIVERSE_PATH) -> Universe:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    b = raw["benchmark"]
    benchmark = Instrument(b["symbol"], b["name"], None, b.get("source_ticker"))
    seen: set[str] = set()
    constituents = []
    for row in raw["constituents"]:
        sym = row["symbol"].strip()
        if sym in seen:
            raise ValueError(f"duplicate symbol in universe: {sym}")
        seen.add(sym)
        constituents.append(
            Instrument(sym, row["name"], row.get("sector"), row.get("source_ticker"))
        )
    if not constituents:
        raise ValueError("universe has no constituents")
    return Universe(raw.get("name", "Universe"), benchmark, constituents)
