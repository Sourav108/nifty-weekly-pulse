"""Regenerate tests/fixtures/talib_reliance.csv. Not run by pytest.

Needs TA-Lib (pip install TA-Lib), deliberately NOT a project dependency: the
point is an independent C implementation to check ours against.
    python tests/fixtures/make_talib_fixture.py
"""
from pathlib import Path

import numpy as np
import pandas as pd
import talib

here = Path(__file__).parent
src = here.parent.parent / "data" / "cache" / "RELIANCE.csv"
d = pd.read_csv(src, index_col="Date", parse_dates=True).loc[:"2026-11-27"].tail(300)
H, L, C = (d[k].to_numpy(float) for k in ("High", "Low", "Close"))
out = d[["High", "Low", "Close"]].copy()
out["talib_rsi_7"] = talib.RSI(C, 7)
out["talib_rsi_14"] = talib.RSI(C, 14)
out["talib_atr_14"] = talib.ATR(H, L, C, 14)
out["talib_sma_50"] = talib.SMA(C, 50)
out["talib_sma_200"] = talib.SMA(C, 200)
out.to_csv(here / "talib_reliance.csv", float_format="%.10f", date_format="%Y-%m-%d")
print(f"wrote {len(out)} rows, TA-Lib {talib.__version__}")
