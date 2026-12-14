"""Self-healing Binance market feed: top-5 book and aggregated trades, spot or USDⓈ-M futures.

Why: on 2026-12-14 every websocket stalled for about 60 s twice while REST kept working.
- Two websocket connections per stream kind (spot: two hosts); each message is delivered once
  (book by update id, trades by aggregate trade id), whichever connection is first.
- A connection that is quiet for too long is dropped and reopened (5 s book, 20 s trades),
  with short connect and ping timeouts and a capped backoff.
- If no book arrives for a symbol for 2 s, the book is polled over REST every 0.5 s until
  the websockets deliver again ("rest" source); about one book a second per coin.
- Trades are gap-free: a jump in aggregate trade ids is filled from REST (`aggTrades?fromId=`)
  before the newer trade is delivered; during a stall trades are polled every 3 s.
Handlers: on_book(sym, recv_ms, payload) with payload {"E", "u", "b", "a"};
          on_trade(sym, recv_ms, payload) with the aggTrade fields {"a", "p", "q", "T", "m"}.
"""

import asyncio
import json
import random
import time
import urllib.request
from collections import Counter

import websockets

WS = {
    ("spot", "book"): ["wss://stream.binance.com:9443/stream?streams=",
                       "wss://data-stream.binance.vision/stream?streams="],
    ("spot", "trades"): ["wss://stream.binance.com:9443/stream?streams=",
                         "wss://data-stream.binance.vision/stream?streams="],
    ("fut", "book"): ["wss://fstream.binance.com/public/stream?streams="] * 2,
    ("fut", "trades"): ["wss://fstream.binance.com/market/stream?streams="] * 2,
}
REST = {"spot": "https://api.binance.com/api/v3", "fut": "https://fapi.binance.com/fapi/v1"}
QUIET_S = {"book": 5.0, "trades": 20.0}
STALL_S = 2.0


def _get(url: str) -> object:
    req = urllib.request.Request(url, headers={"User-Agent": "paper-research"})
    with urllib.request.urlopen(req, timeout=4) as r:
        return json.loads(r.read())


class Feed:
    def __init__(self, market: str, coins: list[str], on_book, on_trade, until: float) -> None:
        self.market, self.coins, self.until = market, [c.lower() for c in coins], until
        self.on_book, self.on_trade = on_book, on_trade
        self.last_u: dict[str, int] = {}
        self.last_a: dict[str, int] = {}
        self.last_book_t: dict[str, float] = {}
        self.locks = {c.upper(): asyncio.Lock() for c in self.coins}
        self.stats: Counter[str] = Counter()
        self.stalled: set[str] = set()

    def log(self, msg: str) -> None:
        print(f"{time.strftime('%H:%M:%S')} feed {self.market}: {msg}", flush=True)

    # ---- delivery with dedupe
    def deliver_book(self, sym: str, p: dict, src: str) -> None:
        u = int(p.get("u") or p.get("lastUpdateId") or 0)
        if u and u <= self.last_u.get(sym, 0):
            self.stats["book_dup"] += 1
            return
        self.last_u[sym] = u
        now = time.time()
        self.last_book_t[sym] = now
        if sym in self.stalled and src == "ws":
            self.stalled.discard(sym)
            self.log(f"{sym} websocket book back")
        self.stats[f"book_{src}"] += 1
        bids, asks = p.get("b") or p.get("bids"), p.get("a") or p.get("asks")
        if bids and asks:
            self.on_book(sym, int(now * 1000), {"E": p.get("E", int(now * 1000)), "u": u, "b": bids, "a": asks})

    async def deliver_trade(self, sym: str, p: dict, src: str) -> None:
        async with self.locks[sym]:
            a = int(p["a"])
            last = self.last_a.get(sym)
            if last is not None and a <= last:
                self.stats["trade_dup"] += 1
                return
            if last is not None and a > last + 1:
                await self.backfill(sym, last + 1, a - 1)
            self._emit_trade(sym, p, src)

    def _emit_trade(self, sym: str, p: dict, src: str) -> None:
        self.last_a[sym] = int(p["a"])
        self.stats[f"trade_{src}"] += 1
        self.on_trade(sym, int(time.time() * 1000), {k: p[k] for k in ("a", "p", "q", "T", "m")})

    async def backfill(self, sym: str, start: int, end: int | None) -> None:
        """Fetch aggregate trades from `start` (to `end` if given) over REST, in order."""
        got = 0
        while end is None or start <= end:
            try:
                rows = await asyncio.to_thread(_get, f"{REST[self.market]}/aggTrades?symbol={sym}&fromId={start}&limit=1000")
            except Exception as exc:
                self.log(f"{sym} backfill failed at id {start}: {type(exc).__name__}")
                self.stats["backfill_fail"] += 1
                return
            rows = [r for r in rows if end is None or int(r["a"]) <= end]
            if not rows:
                break
            for r in rows:
                self._emit_trade(sym, r, "rest")
            got += len(rows)
            start = int(rows[-1]["a"]) + 1
            if len(rows) < 1000 and end is None:
                break
        if got:
            self.log(f"{sym} backfilled {got} trades over REST")

    # ---- websocket connections
    async def conn(self, kind: str, url_base: str, n: int) -> None:
        stream = "depth5@100ms" if kind == "book" else "aggTrade"
        url = url_base + "/".join(f"{c}@{stream}" for c in self.coins)
        backoff = 1.0
        while time.time() < self.until:
            try:
                async with websockets.connect(url, open_timeout=5, ping_interval=10, ping_timeout=10,
                                              close_timeout=2, max_size=2**22) as ws:
                    self.stats["connects"] += 1
                    while time.time() < self.until:
                        m = json.loads(await asyncio.wait_for(ws.recv(), timeout=QUIET_S[kind]))
                        backoff = 1.0
                        sym = m["stream"].split("@")[0].upper()
                        if kind == "book":
                            self.deliver_book(sym, m["data"], "ws")
                        else:
                            await self.deliver_trade(sym, m["data"], "ws")
            except Exception as exc:
                self.stats["disconnects"] += 1
                self.log(f"{kind}#{n} {type(exc).__name__}: {str(exc)[:80]}; retry in {backoff:.0f}s")
                await asyncio.sleep(backoff * (0.5 + random.random()))
                backoff = min(backoff * 2, 8.0)

    # ---- REST fallback during stalls
    async def poll_book(self, sym: str, now: float) -> None:
        try:
            p = await asyncio.to_thread(_get, f"{REST[self.market]}/depth?symbol={sym}&limit=5")
            self.deliver_book(sym, p, "rest")
            self.last_book_t[sym] = now - STALL_S - 0.1  # stay stalled until the websocket delivers
        except Exception as exc:
            self.stats["rest_fail"] += 1
            self.log(f"{sym} REST depth failed: {type(exc).__name__}")

    async def watchdog(self) -> None:
        start = time.time()
        last_trade_poll = 0.0
        while time.time() < self.until:
            await asyncio.sleep(0.5)
            now = time.time()
            for c in self.coins:
                sym = c.upper()
                if now - self.last_book_t.get(sym, start) > STALL_S and sym not in self.stalled:
                    self.stalled.add(sym)
                    self.stats["stalls"] += 1
                    self.log(f"{sym} no websocket book for {STALL_S:.0f}s: REST polling")
            await asyncio.gather(*(self.poll_book(sym, now) for sym in list(self.stalled)))
            if self.stalled and now - last_trade_poll >= 3:
                last_trade_poll = now
                for sym in list(self.stalled):
                    if sym in self.last_a:
                        async with self.locks[sym]:
                            await self.backfill(sym, self.last_a[sym] + 1, None)

    async def run(self) -> None:
        tasks = [self.conn(kind, url, i) for (mk, kind), urls in WS.items() if mk == self.market
                 for i, url in enumerate(urls)]
        await asyncio.gather(*tasks, self.watchdog())
