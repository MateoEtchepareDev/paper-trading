"""Walk-forward research harness (vectorised, local parquet copies in research/data).

Each strategy maps (frame, params) -> target position in [0, 1] (spot, long or cash) decided at
the close, held from the next candle. Cost 0.12% per unit of turnover (0.1% fee + 2 bps slip).

Walk-forward: every TEST months, pick the grid cell with the best Sharpe on the previous TRAIN
months, trade it on the next TEST months. Only those unseen months are stitched and scored.

Usage: uv run python research/wf.py [strategy ...]   (no args: all)
"""

from __future__ import annotations

import itertools
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).parent
DATA = HERE / "data"
COINS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT")
import os
COST = float(os.environ.get("WF_COST", "0.0012"))
TRAIN, TEST = 24, 6  # months
OOS_START = pd.Timestamp("2021-01-01", tz="UTC")
BEAR = pd.Timestamp("2025-01-01", tz="UTC")
PPY = {"1d": 365, "12h": 730, "8h": 1095, "6h": 1460, "4h": 365 * 6, "2h": 365 * 12, "1h": 365 * 24}


def load(sym: str, tf: str) -> pd.DataFrame:
    if tf in ("2h", "6h", "8h", "12h"):
        h = load(sym, "1h")
        return h.resample(tf.replace("h", "h"), origin="epoch").agg(
            {"o": "first", "h": "max", "l": "min", "c": "last", "v": "sum"}).dropna()
    d = pd.read_parquet(DATA / f"{sym}_{tf}.parquet")
    d.index = pd.to_datetime(d.pop("t"), unit="ms", utc=True)
    return d[d.index >= pd.Timestamp("2018-01-01", tz="UTC")]


def strat_returns(df: pd.DataFrame, pos: pd.Series) -> pd.Series:
    pos = pos.clip(0, 1).fillna(0)
    held = pos.shift(1).fillna(0)
    r = df["c"].pct_change().fillna(0)
    return held * r - pos.diff().abs().fillna(0).shift(1).fillna(0) * COST


def sharpe(r: pd.Series, ppy: int) -> float:
    s = r.std()
    return float(r.mean() / s * np.sqrt(ppy)) if s > 0 else 0.0


def stats(r: pd.Series, ppy: int) -> dict:
    eq = (1 + r).cumprod()
    return {
        "ret": round((eq.iloc[-1] - 1) * 100, 1),
        "sharpe": round(sharpe(r, ppy), 2),
        "dd": round(((eq / eq.cummax()) - 1).min() * 100, 1),
    }


# ---------- indicators ----------
def rsi(c: pd.Series, n: int) -> pd.Series:
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn)


def vol_scale(df: pd.DataFrame, target: float, n: int, ppy: int) -> pd.Series:
    n = n * ppy // 365  # n is in days
    v = df["c"].pct_change().rolling(n).std() * np.sqrt(ppy)
    return (target / v).clip(upper=1)


# ---------- strategies: name -> (fn, grid, timeframe) ----------
def tsmom(df, p, ppy):
    return (df["c"].pct_change(p["L"]) > 0).astype(float)


def tsmom_vt(df, p, ppy):
    return tsmom(df, p, ppy) * vol_scale(df, p["tv"], 30, ppy)


def sma_x(df, p, ppy):
    if p["f"] >= p["s"]:
        return None
    return (df["c"].rolling(p["f"]).mean() > df["c"].rolling(p["s"]).mean()).astype(float)


def donch(df, p, ppy):
    hi = df["h"].rolling(p["n"]).max().shift(1)
    lo = df["l"].rolling(p["m"]).min().shift(1)
    sig = pd.Series(np.where(df["c"] > hi, 1.0, np.where(df["c"] < lo, 0.0, np.nan)), df.index)
    return sig.ffill().fillna(0)


def donch_vt(df, p, ppy):
    return donch(df, p, ppy) * vol_scale(df, p["tv"], 30, ppy)


def rsi_rev(df, p, ppy):
    r = rsi(df["c"], p["n"])
    sig = pd.Series(np.where(r < p["lo"], 1.0, np.where(r > p["hi"], 0.0, np.nan)), df.index)
    return sig.ffill().fillna(0)


def boll_rev(df, p, ppy):
    m = df["c"].rolling(p["n"]).mean()
    s = df["c"].rolling(p["n"]).std()
    sig = pd.Series(
        np.where(df["c"] < m - p["k"] * s, 1.0, np.where(df["c"] > m, 0.0, np.nan)), df.index
    )
    return sig.ffill().fillna(0)


def multi_tf(df, p, ppy):
    # trend filter on a slow SMA plus a short-term pullback entry
    trend = df["c"] > df["c"].rolling(p["s"]).mean()
    r = rsi(df["c"], 14)
    sig = pd.Series(np.where(trend & (r < p["lo"]), 1.0, np.where(~trend | (r > 70), 0.0, np.nan)), df.index)
    return sig.ffill().fillna(0)


def dow(df, p, ppy):
    # long only on the chosen weekdays (one bit per day); daily candles
    days = [d for d in range(7) if p["mask"] >> d & 1]
    return pd.Series(df.index.dayofweek.isin(days).astype(float), index=df.index)


def hour(df, p, ppy):
    # long only during a window of UTC hours [h0, h0 + w)
    hrs = [(p["h0"] + i) % 24 for i in range(p["w"])]
    return pd.Series(df.index.hour.isin(hrs).astype(float), index=df.index)


def ens_sma(df, p, ppy):
    # no tuning: average of every fast < slow crossover signal (lengths in candles)
    fs, ss = (10, 20, 50, 100), (50, 100, 200, 400)
    sigs = [(df["c"].rolling(f).mean() > df["c"].rolling(s).mean()).astype(float) for f in fs for s in ss if f < s]
    return sum(sigs) / len(sigs)


def ens_sma_vt(df, p, ppy):
    return ens_sma(df, p, ppy) * vol_scale(df, p["tv"], 30, ppy)


def ens_tsmom(df, p, ppy):
    Ls = (20, 30, 60, 90, 120, 180)  # days
    k = ppy // 365
    return sum((df["c"].pct_change(L * k) > 0).astype(float) for L in Ls) / len(Ls)


def ens_tsmom_vt(df, p, ppy):
    return ens_tsmom(df, p, ppy) * vol_scale(df, p["tv"], 30, ppy)


def sma_x_vt(df, p, ppy):
    base = sma_x(df, p, ppy)
    return None if base is None else base * vol_scale(df, p["tv"], 30, ppy)


def weekend_max(df, p, ppy):
    # Quantpedia: at Friday 21:00 UTC (NYSE close), long if close is a 10-day high; out Monday 14:00 UTC
    c = df["c"]
    hi10 = c.rolling(240).max()
    idx = df.index
    entry = (idx.dayofweek == 4) & (idx.hour == 20)  # candle 20:00-21:00 closes at 21:00
    exitm = (idx.dayofweek == 0) & (idx.hour == 13)
    sig = pd.Series(np.where(entry & (c >= hi10), 1.0, np.where(exitm, 0.0, np.nan)), index=idx)
    # a Friday without a signal stays flat
    sig[entry & (c < hi10)] = 0.0
    return sig.ffill().fillna(0)


S = {
    "tsmom": (tsmom, {"L": [10, 20, 30, 60, 90, 120, 180]}, "1d"),
    "tsmom_vt": (tsmom_vt, {"L": [20, 30, 60, 90, 120], "tv": [0.2, 0.4, 0.6]}, "1d"),
    "sma_x": (sma_x, {"f": [5, 10, 20, 50], "s": [20, 50, 100, 200]}, "1d"),
    "donch": (donch, {"n": [10, 20, 30, 55], "m": [5, 10, 20]}, "1d"),
    "donch_vt": (donch_vt, {"n": [10, 20, 30, 55], "m": [5, 10, 20], "tv": [0.2, 0.4, 0.6]}, "1d"),
    "donch_4h": (donch, {"n": [20, 55, 120, 240], "m": [10, 30, 60, 120]}, "4h"),
    "sma_x_4h": (sma_x, {"f": [10, 20, 50, 100], "s": [50, 100, 200, 400]}, "4h"),
    "sma_x_4h_vt": (sma_x_vt, {"f": [10, 20, 50, 100], "s": [50, 100, 200, 400], "tv": [0.3, 0.5, 0.8]}, "4h"),
    "ens_sma_4h": (ens_sma, {"x": [0]}, "4h"),
    "ens_sma_1d": (ens_sma, {"x": [0]}, "1d"),
    "ens_sma_4h_vt": (ens_sma_vt, {"tv": [0.5]}, "4h"),
    "ens_tsmom_1d": (ens_tsmom, {"x": [0]}, "1d"),
    "ens_tsmom_4h": (ens_tsmom, {"x": [0]}, "4h"),
    "ens_tsmom_4h_vt": (ens_tsmom_vt, {"tv": [0.5]}, "4h"),
    **{f"ens_sma_{t}": (ens_sma, {"x": [0]}, t) for t in ("2h", "6h", "8h", "12h", "1h")},
    **{f"ens_sma_{t}_vt": (ens_sma_vt, {"tv": [0.5]}, t) for t in ("2h", "6h", "8h", "12h", "1d")},
    "weekend_max": (weekend_max, {"x": [0]}, "1h"),
    "rsi_rev": (rsi_rev, {"n": [2, 3, 5, 14], "lo": [10, 20, 30], "hi": [50, 70, 80]}, "1d"),
    "boll_rev": (boll_rev, {"n": [10, 20, 40], "k": [1.5, 2.0, 2.5]}, "1d"),
    "multi_tf": (multi_tf, {"s": [50, 100, 200], "lo": [30, 40, 50]}, "1d"),
    "dow": (dow, {"mask": list(range(1, 128))}, "1d"),
    "hour": (hour, {"h0": list(range(24)), "w": [2, 4, 8, 12]}, "1h"),
}


def grid(g: dict) -> list[dict]:
    keys = list(g)
    return [dict(zip(keys, v)) for v in itertools.product(*g.values())]


def walk_forward(df: pd.DataFrame, fn, cells: list[dict], ppy: int):
    rets = {}
    for i, p in enumerate(cells):
        pos = fn(df, p, ppy)
        if pos is not None:
            rets[i] = strat_returns(df, pos)
    R = pd.DataFrame(rets)
    oos, picks = [], []
    t = OOS_START
    end = df.index[-1]
    while t < end:
        tr = R[(R.index >= t - pd.DateOffset(months=TRAIN)) & (R.index < t)]
        te_end = t + pd.DateOffset(months=TEST)
        te = R[(R.index >= t) & (R.index < te_end)]
        if len(tr) > ppy // 2 and len(te):
            sh = (tr.mean() / tr.std().replace(0, np.nan)).fillna(-np.inf)
            best = sh.idxmax()
            oos.append(te[best])
            picks.append(cells[best])
        t = te_end
    return (pd.concat(oos) if oos else pd.Series(dtype=float)), picks


def run(name: str) -> dict:
    fn, g, tf = S[name]
    ppy = PPY[tf]
    cells = grid(g)
    per, sleeves, holds = {}, [], []
    for sym in COINS:
        df = load(sym, tf)
        oos, picks = walk_forward(df, fn, cells, ppy)
        if oos.empty:
            continue
        hold = df["c"].pct_change().reindex(oos.index).fillna(0)
        bear = oos[oos.index >= BEAR]
        per[sym] = {
            "oos": stats(oos, ppy),
            "hold": stats(hold, ppy),
            "bear": stats(bear, ppy),
            "bear_hold": stats(hold[hold.index >= BEAR], ppy),
            "last_pick": picks[-1],
            "n_picks_distinct": len({json.dumps(p, sort_keys=True) for p in picks}),
        }
        sleeves.append(oos.rename(sym))
        holds.append(hold.rename(sym))
    port = pd.concat(sleeves, axis=1).fillna(0).mean(axis=1)
    hport = pd.concat(holds, axis=1).fillna(0).mean(axis=1)
    out = {
        "strategy": name,
        "tf": tf,
        "cells": len(cells),
        "portfolio": stats(port, ppy),
        "portfolio_hold": stats(hport, ppy),
        "portfolio_bear": stats(port[port.index >= BEAR], ppy),
        "portfolio_bear_hold": stats(hport[hport.index >= BEAR], ppy),
        "coins": per,
    }
    with (HERE / "wf.jsonl").open("a") as f:
        f.write(json.dumps(out) + "\n")
    return out


if __name__ == "__main__":
    names = sys.argv[1:] or list(S)
    print(f"{'strategy':10} {'tf':3} {'OOS ret':>8} {'Sh':>5} {'DD':>6} | {'hold':>7} {'Sh':>5} | {'bear':>6} {'Sh':>5} | {'b.hold':>7}")
    for n in names:
        o = run(n)
        p, h, b, bh = o["portfolio"], o["portfolio_hold"], o["portfolio_bear"], o["portfolio_bear_hold"]
        print(f"{n:10} {o['tf']:3} {p['ret']:8} {p['sharpe']:5} {p['dd']:6} | {h['ret']:7} {h['sharpe']:5} | {b['ret']:6} {b['sharpe']:5} | {bh['ret']:7}", flush=True)
