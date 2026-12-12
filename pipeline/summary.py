"""Latest snapshot -> Markdown for the GitHub Actions job summary. Standard library only.

    python -m pipeline.summary            # prints to stdout
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import DATA_DIR
from .render import fmt_num, fmt_pct, fmt_range


def render_summary(s: dict) -> str:
    w, b, br = s["week"], s["benchmark"], s["breadth"]

    def movers(title: str, items: list[dict]) -> list[str]:
        if not items:
            return [f"**{title}:** none", ""]
        return [f"| {title} | Week |", "|---|---:|",
                *(f'| {m["symbol"]} | {fmt_pct(m["week_change_pct"])} |' for m in items), ""]

    crosses = [f'- {m["symbol"]} crossed **{m["direction"]}** ({fmt_pct(m["pct_vs_dma_200"])} vs 200 DMA)'
               for m in s["dma_200_crosses"]]
    return "\n".join([
        f'Week **{w["id"]}** ({fmt_range(w["start"], w["end"])}, {w["sessions"]} sessions)  ',
        f'{b["name"]} {fmt_num(b["close"])} ({fmt_pct(b["week_change_pct"])}), '
        f'{br["advances"]} advances / {br["declines"]} declines', "",
        *movers("Top gainers", s["top_gainers"]), *movers("Top losers", s["top_losers"]),
        "**Crossed 200 DMA:**" + ("" if crosses else " none"), *([""] + crosses if crosses else []), ""])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data-dir", type=Path, default=DATA_DIR)
    args = ap.parse_args(argv)
    print(render_summary(json.loads((args.data_dir / "latest.json").read_text(encoding="utf-8"))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
