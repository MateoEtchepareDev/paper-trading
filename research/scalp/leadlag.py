"""S9: BTC leads ETH and SOL. Usage: uv run python research/scalp/leadlag.py dev|unseen"""

import sys
from itertools import product
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
import hist_lab as H  # noqa: E402


def zret(p: pd.Series) -> pd.Series:
    r = np.log(p).diff(10)
    return r / r.rolling(3600, min_periods=1800).std().shift(1)


def main() -> None:
    split = sys.argv[1]
    btc = H.load_seconds("BTCUSDT", split)["price"]
    zb = zret(btc)
    for k, hold in product((3.0, 4.0), (30, 60)):
        per, allb = {}, []
        for alt in ("ETHUSDT", "SOLUSDT"):
            pa = H.load_seconds(alt, split)["price"] if "cache" not in globals() else None
            idx = btc.index.intersection(pa.index)
            za, zbb = zret(pa).reindex(idx), zb.reindex(idx)
            with np.errstate(invalid="ignore"):
                up = (zbb > k) & (za < zbb / 2)
                dn = (zbb < -k) & (za > zbb / 2)
            sig = np.where(up, 1, np.where(dn, -1, 0))
            b = H.trades_from_signal(pa.reindex(idx).to_numpy(), sig, hold)
            per[alt] = H.stats(b, H.FEE_TAKER_RT)
            allb.append(b)
        tot = H.stats(np.concatenate(allb), H.FEE_TAKER_RT)
        print(f"S9 {split} k{k} hold{hold}: {tot} | " + " ".join(f"{a[:3]} {v}" for a, v in per.items()))
        H.log({"idea": "S9", "split": split, "cell": {"k": k, "hold": hold}, "all": tot, "per": per})


if __name__ == "__main__":
    main()
