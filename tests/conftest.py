"""Shared fixtures."""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session")
def built_data(tmp_path_factory) -> Path:
    """What `data/` looks like after a clean checkout plus `python -m pipeline.compute`:
    the committed snapshots, plus data/symbols/ regenerated from data/cache/
    (it is gitignored, so tests must never read the working copy's data/symbols/)."""
    from pipeline import compute as C
    from pipeline.config import load_universe

    d = tmp_path_factory.mktemp("data")
    shutil.copytree(ROOT / "data" / "weekly", d / "weekly")
    shutil.copy2(ROOT / "data" / "latest.json", d / "latest.json")
    C.write_symbol_series(load_universe(), ROOT / "data" / "cache", d)
    return d
