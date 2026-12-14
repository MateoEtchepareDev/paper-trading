"""Queue-aware market-making replay on the live futures recording (S5 measured better, S10).

Usage: uv run python research/scalp/live_mm.py [since_local_HH:MM]
For each coin, replay book snapshots (top 5) and trades in time order. The quoter keeps one bid
and one ask at the touch. An order joins the back of its level: queue ahead = level size then.
Queue ahead shrinks by trades at our price (conservative mode), or also by any drop in the level
size (optimistic: cancels are ahead of us). If the touch moves away from our price we cancel and
rejoin at the new touch (back of the queue). If the level vanishes with the touch moving through
us, we are first in line. A fill: a trade through our price, or at our price beyond the queue.
Long or short one unit; exit by the opposite quote (maker), or taker after 30 s or -5 bps (mid).
Variants: plain (S5), exit floor (S5b: the exit quote never below entry + 1 tick) and skew (S10: bid only while imbalance > -0.2, ask only while < 0.2).
Fees per side in bps (maker, taker): VIP0 (2, 5), VIP9 (0, 1.7), MM rebate (-0.5, 1.7).
"""

import json
import math
import sys
import time
from pathlib import Path

LIVE = Path(__file__).parent / "live"
FEES = {"VIP0": (2.0, 5.0), "VIP9": (0.0, 1.7), "rebate": (-0.5, 1.7)}


def load(since_ms: int) -> dict[str, list]:
    ev: dict[str, list] = {}
    for f in sorted(LIVE.glob("fut_*.jsonl")):
        with f.open(encoding="utf-8") as h:
            for line in h:
                try:
                    m = json.loads(line)
                except json.JSONDecodeError:
                    continue
                sym, kind = m["s"].split("@")[0].upper(), m["s"].split("@")[1]
                d = m["d"]
                if kind == "aggTrade":
                    t = int(d["T"])
                    if t >= since_ms:
                        ev.setdefault(sym, []).append((t, 1, float(d["p"]), float(d["q"]), bool(d["m"])))
                else:
                    t = int(d.get("E", m["t"]))
                    if t >= since_ms and d.get("b") and d.get("a"):
                        b = [(float(p), float(q)) for p, q in d["b"]]
                        a = [(float(p), float(q)) for p, q in d["a"]]
                        ev.setdefault(sym, []).append((t, 0, b, a, None))
    for v in ev.values():
        v.sort(key=lambda e: (e[0], e[1]))
    return ev


def level_qty(levels: list, price: float) -> float | None:
    for p, q in levels:
        if p == price:
            return q
    return None


def replay(events: list, skew: bool, optimistic: bool, floor: bool = False) -> list[dict]:
    """Returns round trips: entry/exit kind and gross bps."""
    orders: dict[int, list | None] = {1: None, -1: None}  # side -> [price, queue_ahead]
    pos = None  # {"side", "price", "t", "entry": "maker"}
    trips: list[dict] = []
    bid = ask = 0.0
    imb = 0.0
    tick = 0.0
    for t, kind, x, y, z in events:
        if kind == 0:
            b, a = x, y
            bid, ask = b[0][0], a[0][0]
            bq, aq = sum(q for _, q in b), sum(q for _, q in a)
            imb = (bq - aq) / (bq + aq)
            mid = (bid + ask) / 2
            if pos:
                adverse = pos["side"] * (mid / pos["price"] - 1) * 1e4
                if t - pos["t"] > 30_000 or adverse < -5:
                    px = bid if pos["side"] > 0 else ask
                    trips.append({"gross": pos["side"] * (px / pos["price"] - 1) * 1e4, "exit": "taker"})
                    pos = None
                    orders = {1: None, -1: None}
            for side in (1, -1):
                want = True
                if pos:
                    want = side == -pos["side"]  # only the exit quote
                elif skew:
                    want = imb > -0.2 if side > 0 else imb < 0.2
                if not want:
                    orders[side] = None
                    continue
                touch = bid if side > 0 else ask
                levels = b if side > 0 else a
                o = orders[side]
                if pos and floor:  # S5b: never exit below entry + 1 tick (above for shorts)
                    tick = tick or min(abs(p1 - p2) for (p1, _), (p2, _) in zip(levels, levels[1:]))
                    lim = pos["price"] - side * tick
                    touch = max(touch, lim) if side < 0 else min(touch, lim)
                    if o is None or o[0] != touch:
                        orders[side] = [touch, level_qty(levels, touch) or 0.0]
                    elif optimistic:
                        lq = level_qty(levels, touch)
                        if lq is not None:
                            o[1] = min(o[1], lq)
                    continue
                if o is None or (side > 0 and touch > o[0]) or (side < 0 and touch < o[0]):
                    orders[side] = [touch, level_qty(levels, touch) or 0.0]  # (re)join at the back
                elif o[0] != touch:  # touch moved through us without a trade: level vanished
                    o[1] = 0.0
                elif optimistic:
                    lq = level_qty(levels, touch)
                    if lq is not None:
                        o[1] = min(o[1], lq)
        else:
            price, qty, sell = x, y, z
            side = 1 if sell else -1  # a sell print can fill our bid
            o = orders[side]
            if o is None:
                continue
            filled = False
            if (side > 0 and price < o[0]) or (side < 0 and price > o[0]):
                filled = True
            elif price == o[0]:
                o[1] -= qty
                filled = o[1] < 0
            if not filled:
                continue
            if pos is None:
                pos = {"side": side, "price": o[0], "t": t}
                orders = {1: None, -1: None}
                orders[-side] = None
            elif pos["side"] == -side:
                trips.append({"gross": pos["side"] * (o[0] / pos["price"] - 1) * 1e4, "exit": "maker"})
                pos = None
                orders = {1: None, -1: None}
    return trips


def summarize(trips: list[dict]) -> str:
    if not trips:
        return "no round trips"
    n = len(trips)
    g = sum(t["gross"] for t in trips) / n
    mk = sum(t["exit"] == "maker" for t in trips) / n
    parts = []
    for name, (m, tk) in FEES.items():
        nets = [t["gross"] - m - (m if t["exit"] == "maker" else tk) for t in trips]
        mu = sum(nets) / n
        sd = math.sqrt(sum((x - mu) ** 2 for x in nets) / (n - 1)) if n > 1 else 0
        parts.append(f"{name} {mu:+.2f} (t {mu / (sd / math.sqrt(n)) if sd else 0:+.1f})")
    return f"n {n:5d}, maker exits {mk:.0%}, gross {g:+.2f} bps | net " + " | ".join(parts)


def main() -> None:
    since = 0
    if len(sys.argv) > 1:
        hh, mm = map(int, sys.argv[1].split(":"))
        lt = time.localtime()
        since = int(time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hh, mm, 0, 0, 0, -1)) * 1000)
    ev = load(since)
    for sym, events in sorted(ev.items()):
        hrs = (events[-1][0] - events[0][0]) / 3.6e6
        print(f"{sym} ({hrs:.2f} h, {len(events)} events)")
        for skew in (False, True):
            for opt in (False, True):
                name = f"{'S10 skew' if skew else 'S5 plain'} {'optimistic' if opt else 'conservative'}"
                print(f"  {name:24s} {summarize(replay(events, skew, opt))}")
        for opt in (False, True):
            name = f"S5b exit floor {'optimistic' if opt else 'conservative'}"
            print(f"  {name:24s} {summarize(replay(events, False, opt, floor=True))}")


if __name__ == "__main__":
    main()
