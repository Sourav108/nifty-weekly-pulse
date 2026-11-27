"""Build config/universe.json from an NSE index constituent CSV.

niftyindices.com publishes every index's members as CSV with the columns
"Company Name, Industry, Symbol, Series, ISIN Code", e.g.
    https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv

    python -m pipeline.universe_from_csv ind_nifty500list.csv --name "Nifty 500"

Keeps the existing benchmark and sector_labels from the current universe file
unless overridden. Prints a diff summary (added / removed symbols).
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

from .config import UNIVERSE_PATH


def clean_name(name: str) -> str:
    for suffix in (" Ltd.", " Ltd", " Limited"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def rows_from_csv(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        need = {"Company Name", "Industry", "Symbol"}
        if not need <= set(reader.fieldnames or []):
            raise SystemExit(f"{path}: expected columns {sorted(need)}, got {reader.fieldnames}")
        out, seen = [], set()
        for r in reader:
            sym = r["Symbol"].strip()
            if not sym or sym in seen:
                continue
            seen.add(sym)
            out.append({"symbol": sym, "name": clean_name(r["Company Name"].strip()),
                        "sector": r["Industry"].strip()})
    if not out:
        raise SystemExit(f"{path}: no constituents found")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("csv", type=Path)
    ap.add_argument("--name", required=True, help='display name, e.g. "Nifty 500"')
    ap.add_argument("--out", type=Path, default=UNIVERSE_PATH)
    args = ap.parse_args(argv)

    current = json.loads(args.out.read_text(encoding="utf-8")) if args.out.exists() else {}
    rows = rows_from_csv(args.csv)
    doc = {
        "name": args.name,
        "source_note": f"{args.csv.name}",
        "benchmark": current.get("benchmark", {"symbol": "NIFTY50", "name": "Nifty 50", "source_ticker": "^NSEI"}),
        "sector_labels": current.get("sector_labels", {}),
        "constituents": rows,
    }
    old = {c["symbol"] for c in current.get("constituents", [])}
    new = {r["symbol"] for r in rows}
    args.out.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {len(rows)} constituents to {args.out}")
    print(f"  added {len(new - old)}: {', '.join(sorted(new - old)[:15])}{' ...' if len(new - old) > 15 else ''}")
    print(f"  removed {len(old - new)}: {', '.join(sorted(old - new)[:15])}{' ...' if len(old - new) > 15 else ''}")
    unlabeled = sorted({r['sector'] for r in rows} - set(doc["sector_labels"]))
    if unlabeled:
        print(f"  sectors without a short label (shown in full): {', '.join(unlabeled)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
