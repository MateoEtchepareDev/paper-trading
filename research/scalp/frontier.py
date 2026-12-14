"""Edge frontier: for the extreme tails of simple features, the mean forward return in bps
(signed by the feature, so + means 'follow' works, - means 'fade' works).

Usage: uv run python research/scalp/frontier.py dev|unseen
Features (past only, at each second t): flow z (30 s signed taker notional, z against the past hour),
returns over 10 s, 60 s, 300 s. Forward return from t+1 to t+1+h, h = 30 s, 60 s, 300 s, 900 s.
Overlapping seconds: means are fine, t-statistics would be inflated, so none are printed.
Costs to beat: 4 bps (maker both), 7 bps (maker + taker), 10 bps (taker both).
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
import hist_lab as H  # noqa: E402

HORIZONS = (30, 60, 300, 900)
TAILS = (0.05, 0.01, 0.001)


def features(df: pd.DataFrame) -> dict[str, np.ndarray]:
    f = df["flow"].rolling(30).sum()
    z = ((f - f.rolling(3600, min_periods=1800).mean().shift(1)) / f.rolling(3600, min_periods=1800).std().shift(1))
    lp = np.log(df["price"])
    return {"flowz30": z.to_numpy(), "ret10": lp.diff(10).to_numpy(), "ret60": lp.diff(60).to_numpy(),
            "ret300": lp.diff(300).to_numpy()}


def main() -> None:
    split = sys.argv[1]
    rows = []
    for sym in H.SYMBOLS:
        df = H.load_seconds(sym, split)
        p = df["price"].to_numpy()
        fwd = {h: np.full(len(p), np.nan) for h in HORIZONS}
        for h in HORIZONS:
            fwd[h][: len(p) - 1 - h] = (p[1 + h:] / p[1:-h] - 1) * 1e4
        for name, x in features(df).items():
            ok = ~np.isnan(x)
            for tail in TAILS:
                hi, lo = np.nanquantile(x, 1 - tail), np.nanquantile(x, tail)
                s = np.where(ok & (x >= hi), 1, np.where(ok & (x <= lo), -1, 0))
                for h in HORIZONS:
                    m = (s != 0) & ~np.isnan(fwd[h])
                    rows.append({"sym": sym, "feat": name, "tail": tail, "h": h,
                                 "bps": float(np.mean(s[m] * fwd[h][m]))})
        del df
    t = pd.DataFrame(rows)
    piv = t.pivot_table(index=["feat", "tail"], columns=["h", "sym"], values="bps").round(1)
    pd.set_option("display.width", 220)
    print(f"Signed mean forward move (bps) in the feature's tails, {split}. Beat 4 / 7 / 10 bps to pay fees.")
    print(piv.to_string())


if __name__ == "__main__":
    main()
