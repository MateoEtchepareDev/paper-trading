"""S4 through the app: the book-imbalance scalp sent as real paper futures orders to the app.

Usage: uv run python research/scalp/app_lane.py <until_unix_seconds> [notional_usdt=60]
On BTC, ETH and SOL futures: when the top-5 imbalance passes 0.6 (follow it), a market order
goes to the app (POST /api/orders, market futures); 10 s later a reduce-only market order closes
it. One position per coin, 30 s pause after each trade. Each fill is compared with the book
touch at the decision (buy against the ask, sell against the bid): the difference is the cost of
acting through the app, latency included. Logs research/scalp/paper/app_trades.jsonl.
"""

import asyncio
import json
import sys
import time
import urllib.request
from decimal import ROUND_DOWN, Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from feed import Feed  # noqa: E402

APP = "http://127.0.0.1:8710/api"
COINS = ["btcusdt", "ethusdt", "solusdt"]
STEP = {"BTCUSDT": Decimal("0.001"), "ETHUSDT": Decimal("0.001"), "SOLUSDT": Decimal("1")}
OUT = Path(__file__).parent / "paper" / "app_trades.jsonl"


def _call(method: str, path: str, body: dict | None = None) -> object:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(APP + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read())


def _order(sym: str, side: str, qty: Decimal, reduce_only: bool) -> dict:
    body = {"symbol": sym, "side": side, "type": "MARKET", "quantity": str(qty), "market": "futures"}
    if reduce_only:
        body["reduce_only"] = True
    return _call("POST", "/orders", body)[0]  # type: ignore[index]


def _avg(order_id: int) -> float | None:
    for _ in range(20):
        o = _call("GET", f"/orders/{order_id}?market=futures")
        if o["status"] == "FILLED":  # type: ignore[index]
            return float(o["cummulative_quote_qty"]) / float(o["executed_qty"])  # type: ignore[index]
        time.sleep(0.1)
    return None


class AppLane:
    def __init__(self, until: float, notional: float) -> None:
        self.until, self.notional = until, notional
        self.book: dict[str, tuple[float, float, float]] = {}
        self.busy: dict[str, float] = {}  # sym -> time it may trade again

    def on_book(self, sym: str, _recv: int, d: dict) -> None:
        b, a = d["b"], d["a"]
        bq, aq = sum(float(q) for _, q in b), sum(float(q) for _, q in a)
        self.book[sym] = (float(b[0][0]), float(a[0][0]), (bq - aq) / (bq + aq))
        bid, ask, imb = self.book[sym]
        if time.time() < self.busy.get(sym, 0) or abs(imb) <= 0.6:
            return
        self.busy[sym] = float("inf")
        asyncio.get_running_loop().create_task(self.trade(sym, 1 if imb > 0 else -1, bid, ask, imb))

    async def trade(self, sym: str, side: int, bid: float, ask: float, imb: float) -> None:
        qty = (Decimal(str(self.notional)) / Decimal(str(ask))).quantize(STEP[sym], rounding=ROUND_DOWN)
        rec: dict = {"sym": sym, "side": side, "imb": round(imb, 3), "t": int(time.time() * 1000),
                     "touch_in": ask if side > 0 else bid}
        try:
            o = await asyncio.to_thread(_order, sym, "BUY" if side > 0 else "SELL", qty, False)
            rec["in"] = await asyncio.to_thread(_avg, o["order_id"])
            await asyncio.sleep(10)
            b2, a2, _ = self.book[sym]
            rec["touch_out"] = b2 if side > 0 else a2
            o2 = await asyncio.to_thread(_order, sym, "SELL" if side > 0 else "BUY", qty, True)
            rec["out"] = await asyncio.to_thread(_avg, o2["order_id"])
            if rec["in"] and rec["out"]:
                rec["gross_bps"] = round(side * (rec["out"] / rec["in"] - 1) * 1e4, 3)
                rec["slip_in_bps"] = round(side * (rec["in"] / rec["touch_in"] - 1) * 1e4, 3)
                rec["slip_out_bps"] = round(-side * (rec["out"] / rec["touch_out"] - 1) * 1e4, 3)
        except Exception as exc:
            rec["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
        with OUT.open("a", encoding="utf-8") as h:
            h.write(json.dumps(rec) + "\n")
        self.busy[sym] = time.time() + 30

    async def main(self) -> None:
        OUT.parent.mkdir(parents=True, exist_ok=True)
        feed = Feed("fut", COINS, self.on_book, lambda *_: None, self.until)
        await feed.run()


if __name__ == "__main__":
    until = float(sys.argv[1])
    notional = float(sys.argv[2]) if len(sys.argv) > 2 else 60.0
    asyncio.run(AppLane(until, notional).main())
