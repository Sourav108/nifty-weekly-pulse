"""A clean checkout (no data/symbols/) must rebuild the committed site exactly,
from data/cache/ plus the committed snapshots. This is what the weekly Action does."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from pipeline import compute as C
from pipeline import render as R

ROOT = Path(__file__).resolve().parent.parent


def tracked_files() -> list[str]:
    if shutil.which("git") is None or not (ROOT / ".git").exists():
        pytest.skip("needs a git checkout")
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
    return [p for p in out.decode().split("\0") if p]


def clean_checkout(dst: Path) -> list[str]:
    """Copy just the tracked inputs (config/ and data/) as a fresh clone would have them."""
    files = tracked_files()
    for rel in files:
        if rel.startswith(("config/", "data/")):
            (dst / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / rel, dst / rel)
    return files


def test_data_symbols_is_not_tracked():
    files = tracked_files()
    assert not [f for f in files if f.startswith("data/symbols/")]
    assert any(f.startswith("data/cache/") for f in files)


def test_clean_checkout_rebuilds_committed_site_exactly(tmp_path):
    files = clean_checkout(tmp_path)
    data = tmp_path / "data"
    assert not (data / "symbols").exists()

    # what the Action runs after fetch: compute (regenerates data/symbols), then render
    assert C.main(["--universe", str(tmp_path / "config/universe.json"),
                   "--cache-dir", str(data / "cache"), "--data-dir", str(data)]) == 0
    assert len(list((data / "symbols").glob("*.json"))) == len(json.loads((data / "latest.json").read_text())["constituents"])
    R.build(data, tmp_path / "site", tmp_path / "config/universe.json")

    committed = sorted(f for f in files if f.startswith("site/"))
    rebuilt = sorted(p.relative_to(tmp_path).as_posix() for p in (tmp_path / "site").rglob("*") if p.is_file())
    assert rebuilt == committed, "file list differs from the committed site/"
    differing = [f for f in committed if (tmp_path / f).read_bytes() != (ROOT / f).read_bytes()]
    assert not differing, (f"{len(differing)} file(s) differ from the committed site/, e.g. {differing[:3]}. "
                           "If you changed render code, re-run `python -m pipeline.render` and commit site/.")


def test_render_refuses_to_run_without_series(tmp_path):
    clean_checkout(tmp_path)
    with pytest.raises(SystemExit, match="run `python -m pipeline.compute` first"):
        R.build(tmp_path / "data", tmp_path / "site", tmp_path / "config/universe.json")


def test_render_refuses_stale_series(tmp_path, built_data):
    data = tmp_path / "data"
    shutil.copytree(built_data, data)
    f = data / "symbols" / "RELIANCE.json"
    doc = json.loads(f.read_text())
    doc["as_of"] = "2026-11-20"
    f.write_text(json.dumps(doc))
    with pytest.raises(SystemExit, match="RELIANCE.json is as of 2026-11-20"):
        R.build(data, tmp_path / "site")
