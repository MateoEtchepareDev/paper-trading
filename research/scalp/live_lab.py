"""Scalping study on the live recording (research/scalp/live/fut_*.jsonl).

Usage: uv run python research/scalp/live_lab.py [s2s3] [s4] [s5]
S4: top-5 book imbalance, follow when |imb| > 0.6, taker in at the touch, out after 10 s.
S5: passive quotes at the touch; a quote fills when a later trade prints strictly through it;
    markout = mid after h seconds against the fill price, in bps, for the filled side.
S2/S3 on live: the same rules and presets as hist_lab.py, on a 1 s grid built from live trades.
"""

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
import hist_lab as H  # noqa: E402

LIVE = Path(__file__).parent / "live"


def load(market: str = "fut") -> tuple[dict, dict]:
    books: dict[str, list] = {}
    trades: dict[str, list] = {}
    for f in sorted(LIVE.glob(f"{market}_*.jsonl")):
        with f.open(encoding="utf-8") as h:
            for line in h:
                try:
                    m = json.loads(line)
                except json.JSONDecodeError:
                    continue
                sym, kind = m["s"].split("@")[0].upper(), m["s"].split("@")[1]
                d = m["d"]
                if kind == "aggTrade":
                    trades.setdefault(sym, []).append((d["T"], float(d["p"]), float(d["q"]), d["m"]))
                else:
                    bids, asks = d.get("b") or d.get("bids"), d.get("a") or d.get("asks")
                    if not bids or not asks:
                        continue
                    bq = sum(float(q) for _, q in bids)
                    aq = sum(float(q) for _, q in asks)
                    ts = d.get("E", m["t"])
                    books.setdefault(sym, []).append((ts, float(bids[0][0]), float(asks[0][0]), (bq - aq) / (bq + aq)))
    B = {s: pd.DataFrame(v, columns=["ts", "bid", "ask", "imb"]).sort_values("ts").reset_index(drop=True) for s, v in books.items()}
    T = {s: pd.DataFrame(v, columns=["ts", "price", "qty", "sell"]).sort_values("ts").reset_index(drop=True) for s, v in trades.items()}
    return B, T


def s4(B: dict) -> None:
    print("S4 imbalance > 0.6, follow; mid move after (bps, signed) and taker net after 10 s (10 bps fee)")
    for sym, b in B.items():
        ts, bid, ask, imb = (b[c].to_numpy() for c in ("ts", "bid", "ask", "imb"))
        mid = (bid + ask) / 2
        sig = np.where(imb > 0.6, 1, np.where(imb < -0.6, -1, 0))
        res, i = [], 0
        nz = np.flatnonzero(sig)
        k = 0
        moves = {1: [], 10: [], 60: []}
        while k < len(nz):
            i = nz[k]
            ex = np.searchsorted(ts, ts[i] + 10_000)
            if ex >= len(ts):
                break
            d = sig[i]
            e = i + 1  # next snapshot
            entry = ask[e] if d > 0 else bid[e]
            exitp = bid[ex] if d > 0 else ask[ex]
            res.append(d * (exitp / entry - 1) * 1e4)
            for h in moves:
                j = min(np.searchsorted(ts, ts[i] + h * 1000), len(ts) - 1)
                moves[h].append(d * (mid[j] / mid[i] - 1) * 1e4)
            k = np.searchsorted(nz, ex + 1)
        r = np.array(res)
        print(f"  {sym}: share of time signalled {np.mean(sig != 0):.0%}, trades {len(r)}, "
              + " ".join(f"mid+{h}s {np.mean(v):.2f}" for h, v in moves.items())
              + f" | taker {H.stats(r, H.FEE_TAKER_RT)}")


def s5(B: dict, T: dict) -> None:
    print("S5 passive at the touch: markout of maker fills (bps, + is good for the quoter); maker round trip costs 4 bps")
    for sym, b in B.items():
        t = T[sym]
        bts, bid, ask = b["ts"].to_numpy(), b["bid"].to_numpy(), b["ask"].to_numpy()
        mid = (bid + ask) / 2
        tts, tp, sell = t["ts"].to_numpy(), t["price"].to_numpy(), t["sell"].to_numpy()
        # book state just before each trade
        j = np.searchsorted(bts, tts, side="right") - 1
        ok = j >= 0
        jj = np.clip(j, 0, None)
        buy_fill = ok & sell & (tp < bid[jj])   # our bid was traded through
        sell_fill = ok & ~sell & (tp > ask[jj])  # our ask was traded through
        out = []
        for h in (1, 10, 60):
            k = np.clip(np.searchsorted(bts, tts + h * 1000), 0, len(bts) - 1)
            mb = (mid[k][buy_fill] / bid[jj][buy_fill] - 1) * 1e4
            ms = (1 - mid[k][sell_fill] / ask[jj][sell_fill]) * 1e4
            out.append(f"{h}s {np.mean(np.concatenate([mb, ms])):+.2f}")
        hours = (tts[-1] - tts[0]) / 3.6e6
        print(f"  {sym}: fills/hour {(buy_fill.sum() + sell_fill.sum()) / hours:.0f}, markout " + " ".join(out))


def grid_from_trades(t: pd.DataFrame) -> pd.DataFrame:
    sec = (t["ts"] // 1000).to_numpy()
    notional = (t["price"] * t["qty"]).to_numpy()
    g = pd.DataFrame({"sec": sec, "price": t["price"].to_numpy(),
                      "flow": np.where(t["sell"].to_numpy(), -notional, notional)})
    agg = g.groupby("sec").agg(price=("price", "last"), flow=("flow", "sum"))
    agg = agg.reindex(pd.RangeIndex(agg.index.min(), agg.index.max() + 1))
    agg["price"] = agg["price"].ffill()
    agg["flow"] = agg["flow"].fillna(0.0)
    return agg


def main() -> None:
    which = sys.argv[1:] or ["s2s3", "s4", "s5"]
    B, T = load("fut")
    hrs = {s: round((v["ts"].iloc[-1] - v["ts"].iloc[0]) / 3.6e6, 2) for s, v in T.items()}
    print(f"live futures recording, hours per coin: {hrs}")
    if "s4" in which:
        s4(B)
    if "s5" in which:
        s5(B, T)
    if "s2s3" in which and len(sys.argv) > 2 and sys.argv[2].startswith("{"):
        pass
    if "s2s3" in which:
        data = {s: grid_from_trades(T[s]) for s in H.SYMBOLS if s in T}
        for name, cells in (("S2", PRESETS["S2"]), ("S3", PRESETS["S3"])):
            for c in cells:
                per, allb = {}, []
                for sym, df in data.items():
                    sig = H.s2_signal(df, c["look"], c["z"]) if name == "S2" else H.s3_signal(df, c["k"])
                    bb = H.trades_from_signal(df["price"].to_numpy(), sig, c["hold"])
                    per[sym] = H.stats(bb, H.FEE_TAKER_RT)
                    allb.append(bb)
                print(f"  live {name} {c}: {H.stats(np.concatenate(allb), H.FEE_TAKER_RT)} "
                      + " ".join(f"{s[:3]} {v}" for s, v in per.items()))


PRESETS = {"S2": [{"look": 30, "z": 2.0, "hold": 60}], "S3": [{"k": 3.0, "hold": 300}]}

if __name__ == "__main__":
    main()
