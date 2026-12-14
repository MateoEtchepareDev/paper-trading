"""Live paper scalper: many small trades on the real-time Binance USDⓈ-M book and trades.

Usage: uv run python research/scalp/scalper.py <until_unix_seconds>
Lanes (independent paper books, 100 USDT a trade, VIP0 fees: taker 5 bps, maker 2 bps):
  imb_taker   S4: top-5 imbalance > 0.6 follow, taker in and out, out after 10 s
  flow_taker  S2: 30 s signed taker flow z > 2 follow, taker, out after 60 s
  fade_taker  S3: 1 m return beyond 3 sigma, fade, taker, out after 300 s
  mm_cons     S5: quote both sides at the touch; maker fill only when a trade prints through
  mm_opt      S5 optimistic: maker fill when a trade prints at our price (queue ignored)
  imbmm_cons  maker entry on the side the imbalance favours (> 0.5), same fill rule as mm_cons
  shock_follow S6: 1 m return beyond 4 sigma, follow, taker, out after 300 s (added 03:00)
  imb_bracket / flow_bracket: the imb / flow signal, taker in, take profit +15 bps (maker
  limit, fills when a trade prints through), stop -10 bps or 300 s (taker). Added live 02:30.
Maker lanes exit with a maker order at the touch, or a taker stop after 30 s or -5 bps.
Taker fills use the book snapshot after the signal (about 100 ms latency): buy at ask, sell at bid.
Output: research/scalp/paper/trades.jsonl and status.json (every 30 s).
"""

import asyncio
import json
import math
import sys
import time
from collections import deque
from pathlib import Path

import websockets

COINS = ["btcusdt", "ethusdt", "solusdt"]
BOOK_URL = "wss://fstream.binance.com/public/stream?streams=" + "/".join(f"{c}@depth5@100ms" for c in COINS)
TRADE_URL = "wss://fstream.binance.com/market/stream?streams=" + "/".join(f"{c}@aggTrade" for c in COINS)
TAKER, MAKER = 5.0, 2.0  # bps per side
NOTIONAL = 100.0
OUT = Path(__file__).parent / "paper"


class Feat:
    """Rolling features of one symbol."""

    def __init__(self) -> None:
        self.bid = self.ask = 0.0
        self.imb = 0.0
        self.book_ts = 0
        self.flow = deque()  # (ts ms, signed notional) last 30 s
        self.flow30 = 0.0
        self.flow_hist = deque(maxlen=3600)  # 30 s flow sampled each second
        self.last_sample = 0
        self.min_close = deque(maxlen=61)
        self.cur_min = None
        self.last_price = 0.0
        self.z = 0.0
        self.shock_z = 0.0  # last closed 1 m return in sigmas of the prior hour
        self.shock_min = 0  # minute the shock_z belongs to

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2

    def on_trade(self, ts: int, price: float, qty: float, sell: bool) -> None:
        v = -price * qty if sell else price * qty
        self.flow.append((ts, v))
        self.flow30 += v
        while self.flow and self.flow[0][0] < ts - 30_000:
            self.flow30 -= self.flow.popleft()[1]
        self.last_price = price
        sec = ts // 1000
        if sec != self.last_sample:
            self.last_sample = sec
            h = self.flow_hist
            if len(h) >= 300:
                mu = sum(h) / len(h)
                sd = math.sqrt(sum((x - mu) ** 2 for x in h) / (len(h) - 1)) or 1.0
                self.z = (self.flow30 - mu) / sd
            h.append(self.flow30)
        m = ts // 60_000
        if self.cur_min is None:
            self.cur_min = m
        if m != self.cur_min:
            self.cur_min = m
            self.min_close.append(self.last_price)
            c = list(self.min_close)
            if len(c) >= 22:
                rets = [math.log(c[i] / c[i - 1]) for i in range(1, len(c))]
                last, past = rets[-1], rets[:-1]
                mu = sum(past) / len(past)
                sd = math.sqrt(sum((x - mu) ** 2 for x in past) / (len(past) - 1))
                self.shock_z = last / sd if sd else 0.0
                self.shock_min = m


class Lane:
    def __init__(self, name: str) -> None:
        self.name = name
        self.pos: dict[str, dict] = {}  # sym -> open position
        self.quotes: dict[str, list] = {}  # sym -> [(side, price)] resting maker orders
        self.pending: dict[str, tuple] = {}  # sym -> (action, side, reason) for next book
        self.n = 0
        self.pnl = 0.0
        self.fees = 0.0
        self.wins = 0
        self.net_bps: list[float] = []
        self.gross_bps: list[float] = []
        self.used: dict[str, int] = {}

    def close(self, sym: str, ts: int, price: float, fee_bps: float, reason: str, log) -> None:
        p = self.pos.pop(sym)
        gross = p["side"] * (price / p["price"] - 1) * 1e4
        fee = p["fee"] + fee_bps
        net = gross - fee
        self.n += 1
        self.pnl += net * NOTIONAL / 1e4
        self.fees += fee * NOTIONAL / 1e4
        self.wins += net > 0
        self.net_bps.append(net)
        self.gross_bps.append(gross)
        log({"lane": self.name, "sym": sym, "side": p["side"], "t_in": p["ts"], "t_out": ts,
             "in": p["price"], "out": price, "gross_bps": round(gross, 3), "fee_bps": fee,
             "net_bps": round(net, 3), "reason": reason})


class Scalper:
    def __init__(self, until: float) -> None:
        self.until = until
        self.f = {c.upper(): Feat() for c in COINS}
        self.lanes = {n: Lane(n) for n in ("imb_taker", "flow_taker", "fade_taker", "mm_cons", "mm_opt", "imbmm_cons",
                                                "imb_bracket", "flow_bracket", "shock_follow")}
        OUT.mkdir(parents=True, exist_ok=True)
        self.tf = (OUT / "trades.jsonl").open("a", encoding="utf-8")
        self.started = time.time()

    def log(self, rec: dict) -> None:
        self.tf.write(json.dumps(rec) + "\n")
        self.tf.flush()

    # ---- book: taker executions and signals
    def on_book(self, sym: str, ts: int, bids: list, asks: list) -> None:
        f = self.f[sym]
        f.bid, f.ask, f.book_ts = float(bids[0][0]), float(asks[0][0]), ts
        bq, aq = sum(float(q) for _, q in bids), sum(float(q) for _, q in asks)
        f.imb = (bq - aq) / (bq + aq)
        for lane in self.lanes.values():
            pend = lane.pending.pop(sym, None)
            if pend:
                action, side, reason = pend
                px = f.ask if side > 0 else f.bid
                if action == "open" and sym not in lane.pos:
                    lane.pos[sym] = {"side": side, "price": px, "ts": ts, "fee": TAKER}
                elif action == "close" and sym in lane.pos:
                    lane.close(sym, ts, px, TAKER, reason, self.log)
        self.taker_rules(sym, ts, f)
        self.maker_rules(sym, ts, f)
        self.bracket_rules(sym, ts, f)

    def bracket_rules(self, sym: str, ts: int, f: Feat) -> None:
        sigs = {"imb_bracket": 1 if f.imb > 0.6 else -1 if f.imb < -0.6 else 0,
                "flow_bracket": 1 if f.z > 2 else -1 if f.z < -2 else 0}
        for name, sig in sigs.items():
            lane = self.lanes[name]
            if sym in lane.pending:
                continue
            p = lane.pos.get(sym)
            if p:
                adverse = p["side"] * (f.mid / p["price"] - 1) * 1e4
                if adverse < -10 or ts - p["ts"] > 300_000:
                    lane.quotes[sym] = []
                    lane.pending[sym] = ("close", -p["side"], "stop" if adverse < -10 else "time")
                else:
                    lane.quotes[sym] = [(-p["side"], p["price"] * (1 + p["side"] * 15e-4))]
            elif sig:
                lane.pending[sym] = ("open", sig, "signal")

    def taker_rules(self, sym: str, ts: int, f: Feat) -> None:
        rules = {
            "imb_taker": (1 if f.imb > 0.6 else -1 if f.imb < -0.6 else 0, 10_000),
            "flow_taker": (1 if f.z > 2 else -1 if f.z < -2 else 0, 60_000),
            "fade_taker": (-1 if f.shock_z > 3 else 1 if f.shock_z < -3 else 0, 300_000),
            "shock_follow": (1 if f.shock_z > 4 else -1 if f.shock_z < -4 else 0, 300_000),
        }
        for name, (sig, hold) in rules.items():
            lane = self.lanes[name]
            if sym in lane.pending:
                continue
            p = lane.pos.get(sym)
            if p:
                if ts - p["ts"] >= hold:
                    lane.pending[sym] = ("close", -p["side"], "time")
            elif sig:
                if name in ("fade_taker", "shock_follow"):
                    if lane.used.get(sym) == f.shock_min:
                        continue  # one trade per shock minute
                    lane.used[sym] = f.shock_min
                lane.pending[sym] = ("open", sig, "signal")

    def maker_rules(self, sym: str, ts: int, f: Feat) -> None:
        for name in ("mm_cons", "mm_opt", "imbmm_cons"):
            lane = self.lanes[name]
            p = lane.pos.get(sym)
            if p:
                adverse = p["side"] * (f.mid / p["price"] - 1) * 1e4
                if (ts - p["ts"] > 30_000 or adverse < -5) and sym not in lane.pending:
                    lane.quotes.pop(sym, None)
                    lane.pending[sym] = ("close", -p["side"], "stop" if adverse < -5 else "time")
                else:  # exit quote at the touch on the other side
                    lane.quotes[sym] = [(-p["side"], f.ask if p["side"] > 0 else f.bid)]
            elif name == "imbmm_cons":
                side = 1 if f.imb > 0.5 else -1 if f.imb < -0.5 else 0
                lane.quotes[sym] = [(side, f.bid if side > 0 else f.ask)] if side else []
            else:
                lane.quotes[sym] = [(1, f.bid), (-1, f.ask)]

    # ---- trades: maker fills and features
    def on_trade(self, sym: str, ts: int, price: float, qty: float, sell: bool) -> None:
        self.f[sym].on_trade(ts, price, qty, sell)
        for name in ("mm_cons", "mm_opt", "imbmm_cons", "imb_bracket", "flow_bracket"):
            lane = self.lanes[name]
            opt = name == "mm_opt"
            for side, qp in list(lane.quotes.get(sym, [])):
                hit = (sell and (price < qp or (opt and price <= qp))) if side > 0 else \
                      (not sell and (price > qp or (opt and price >= qp)))
                if not hit:
                    continue
                p = lane.pos.get(sym)
                if p is None:
                    lane.pos[sym] = {"side": side, "price": qp, "ts": ts, "fee": MAKER}
                elif p["side"] == -side:
                    lane.close(sym, ts, qp, MAKER, "maker", self.log)
                    lane.pending.pop(sym, None)
                lane.quotes[sym] = []
                break

    def status(self) -> dict:
        out = {"at": time.strftime("%H:%M:%S"), "minutes": round((time.time() - self.started) / 60, 1), "lanes": {}}
        for n, l in self.lanes.items():
            nb = l.net_bps
            gb = sum(l.gross_bps) / len(l.gross_bps) if l.gross_bps else 0.0
            mean = sum(nb) / len(nb) if nb else 0.0
            sd = math.sqrt(sum((x - mean) ** 2 for x in nb) / (len(nb) - 1)) if len(nb) > 1 else 0.0
            out["lanes"][n] = {"trades": l.n, "net_usdt": round(l.pnl, 3), "fees_usdt": round(l.fees, 3),
                               "mean_gross_bps": round(gb, 2), "mean_net_bps": round(mean, 2), "t": round(mean / (sd / math.sqrt(len(nb))), 2) if sd else 0,
                               "hit": round(l.wins / l.n, 3) if l.n else 0, "open": len(l.pos)}
        (OUT / "status.json").write_text(json.dumps(out, indent=1))
        return out

    async def stream(self, url: str, handler) -> None:
        while time.time() < self.until:
            try:
                async with websockets.connect(url, ping_interval=20) as ws:
                    while time.time() < self.until:
                        m = json.loads(await asyncio.wait_for(ws.recv(), timeout=30))
                        handler(m["stream"].split("@")[0].upper(), m["data"])
            except Exception as exc:
                print(f"stream error {type(exc).__name__}: {exc}", flush=True)
                await asyncio.sleep(2)

    async def reporter(self) -> None:
        while time.time() < self.until:
            await asyncio.sleep(30)
            self.status()

    async def main(self) -> None:
        await asyncio.gather(
            self.stream(BOOK_URL, lambda s, d: self.on_book(s, d["E"], d["b"], d["a"])),
            self.stream(TRADE_URL, lambda s, d: self.on_trade(s, d["T"], float(d["p"]), float(d["q"]), d["m"])),
            self.reporter())
        print(json.dumps(self.status(), indent=1))


if __name__ == "__main__":
    asyncio.run(Scalper(float(sys.argv[1])).main())
