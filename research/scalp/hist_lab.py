"""Scalping study on Binance futures aggTrades (S1 cost reality, S2 flow momentum, S3 shock fade).

Usage: uv run python research/scalp/hist_lab.py dev|unseen [s1|s2|s3 ...] [--cells preset]
Every S2/S3 cell run is appended to research/scalp/results.jsonl (attempt count).
Taker round trip 10 bps. Entry is the price one second after the signal second closes,
exit the price `hold` seconds later (1 s grid of last trade prices).
"""

import json
import sys
import time
from datetime import date, timedelta
from itertools import product
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).parent
SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
SPLITS = {"dev": ("2026-11-24", "2026-12-07"), "unseen": ("2026-12-08", "2026-12-12")}
FEE_TAKER_RT = 10.0  # bps


def days(split: str) -> list[str]:
    a, b = (date.fromisoformat(x) for x in SPLITS[split])
    return [(a + timedelta(n)).isoformat() for n in range((b - a).days + 1)]


def load_seconds(symbol: str, split: str) -> pd.DataFrame:
    """1 s grid: price (last trade, forward filled) and flow (signed taker notional, USDT)."""
    parts = [pd.read_parquet(HERE / "hist" / f"{symbol}_{d}.parquet") for d in days(split)]
    t = pd.concat(parts, ignore_index=True)
    sec = (t["ts"] // 1000).to_numpy()
    notional = (t["price"] * t["qty"]).to_numpy()
    signed = np.where(t["sell"].to_numpy(), -notional, notional)
    g = pd.DataFrame({"sec": sec, "price": t["price"].to_numpy(), "flow": signed})
    agg = g.groupby("sec").agg(price=("price", "last"), flow=("flow", "sum"))
    full = pd.RangeIndex(agg.index.min(), agg.index.max() + 1)
    agg = agg.reindex(full)
    agg["price"] = agg["price"].ffill()
    agg["flow"] = agg["flow"].fillna(0.0)
    return agg


def trades_from_signal(price: np.ndarray, sig: np.ndarray, hold: int, delay: int = 1) -> np.ndarray:
    """Non-overlapping trades; sig in {-1,0,1} per second. Returns gross bps per trade."""
    out, i, n = [], 0, len(price)
    nz = np.flatnonzero(sig)
    k = 0
    while k < len(nz):
        i = nz[k]
        e, x = i + delay, i + delay + hold
        if x >= n:
            break
        out.append(sig[i] * (price[x] / price[e] - 1) * 1e4)
        k = np.searchsorted(nz, x + 1)
    return np.array(out)


def stats(bps: np.ndarray, fee: float) -> dict:
    net = bps - fee
    n = len(net)
    if n < 2:
        return {"n": n, "gross": float(bps.mean()) if n else 0.0, "net": 0.0, "t": 0.0}
    return {"n": n, "gross": round(float(bps.mean()), 2), "net": round(float(net.mean()), 2),
            "t": round(float(net.mean() / (net.std(ddof=1) / np.sqrt(n))), 2),
            "hit": round(float((net > 0).mean()), 3)}


def s1(data: dict[str, pd.DataFrame]) -> None:
    print("S1 share of |move| above cost (bps): horizon -> >4 / >10 / >20, median |move|")
    for sym, df in data.items():
        p = df["price"].to_numpy()
        row = []
        for h in (10, 30, 60, 300, 900):
            m = np.abs(p[h:] / p[:-h] - 1)[::h] * 1e4
            row.append(f"{h}s {np.mean(m > 4):.0%}/{np.mean(m > 10):.0%}/{np.mean(m > 20):.0%} med {np.median(m):.1f}")
        print(f"  {sym}: " + " | ".join(row))


def s2_signal(df: pd.DataFrame, look: int, z: float) -> np.ndarray:
    f = df["flow"].rolling(look).sum()
    mu = f.rolling(3600, min_periods=1800).mean().shift(1)
    sd = f.rolling(3600, min_periods=1800).std().shift(1)
    zz = ((f - mu) / sd).to_numpy()
    return np.where(zz > z, 1, np.where(zz < -z, -1, 0))


def s3_signal(df: pd.DataFrame, k: float) -> np.ndarray:
    """At each minute close: 1 m return beyond k sigma of the prior 60 one-minute returns -> fade."""
    p = df["price"]
    r = np.log(p).diff(60)
    sig = np.zeros(len(p), dtype=int)
    idx = np.arange(len(p))
    mins = idx[(df.index.to_numpy() % 60) == 59]
    rm = r.to_numpy()[mins]
    sd = pd.Series(rm).rolling(60, min_periods=30).std().shift(1).to_numpy()
    with np.errstate(invalid="ignore"):
        fade = np.where(rm > k * sd, -1, np.where(rm < -k * sd, 1, 0))
    sig[mins] = fade
    return sig


def s8_signal(df: pd.DataFrame, k: float) -> np.ndarray:
    """Fade a 5 m return beyond k sigma of the past 6 h of 5 m returns (per second, past only)."""
    r = np.log(df["price"]).diff(300)
    sd = r.rolling(6 * 3600, min_periods=3600).std().shift(1)
    rr, ss = r.to_numpy(), sd.to_numpy()
    with np.errstate(invalid="ignore"):
        return np.where(rr > k * ss, -1, np.where(rr < -k * ss, 1, 0))


def log(rec: dict) -> None:
    with (HERE / "results.jsonl").open("a", encoding="utf-8") as h:
        h.write(json.dumps(rec) + "\n")


def run_grid(name: str, data: dict, cells: list[dict], split: str) -> None:
    print(f"{name} ({split}), taker round trip {FEE_TAKER_RT} bps; per cell: all coins, then per coin net")
    for c in cells:
        per, allb = {}, []
        for sym, df in data.items():
            if name == "S2":
                sig = s2_signal(df, c["look"], c["z"])
            elif name == "S8":
                sig = s8_signal(df, c["k"])
            else:
                sig = s3_signal(df, c["k"]) * (-1 if name == "S6" else 1)
            b = trades_from_signal(df["price"].to_numpy(), sig, c["hold"])
            per[sym] = stats(b, c.get("fee", FEE_TAKER_RT))
            allb.append(b)
        tot = stats(np.concatenate(allb), c.get("fee", FEE_TAKER_RT))
        print(f"  {c}: {tot} | " + " ".join(f"{s[:3]} n{v['n']} g{v['gross']} net{v['net']}" for s, v in per.items()))
        log({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "idea": name, "split": split, "cell": c,
             "all": tot, "per": per})


def main() -> None:
    split = sys.argv[1]
    which = [a for a in sys.argv[2:] if not a.startswith("--")] or ["s1", "s2", "s3"]
    preset = "--cells" in sys.argv and sys.argv[sys.argv.index("--cells") + 1]
    data = {s: load_seconds(s, split) for s in SYMBOLS}
    if "s1" in which:
        s1(data)
    if "s2" in which:
        cells = [{"look": lk, "z": z, "hold": h} for lk, z, h in product((10, 30, 60), (2.0, 3.0), (30, 60))]
        if preset:
            cells = [json.loads(x) for x in preset.split(";")]
        run_grid("S2", data, cells, split)
    if "s3" in which:
        cells = [{"k": k, "hold": h} for k, h in product((3.0, 4.0), (60, 300, 900))]
        if preset:
            cells = [json.loads(x) for x in preset.split(";")]
        run_grid("S3", data, cells, split)
    if "s6" in which:
        run_grid("S6", data, [{"k": 4.0, "hold": 300, "fee": 10.0}, {"k": 4.0, "hold": 300, "fee": 7.0}], split)
    if "s8" in which:
        cells = [{"k": k, "hold": h} for k, h in product((3.0, 4.0), (300, 900))]
        if preset:
            cells = [json.loads(x) for x in preset.split(";")]
        run_grid("S8", data, cells, split)


if __name__ == "__main__":
    main()
