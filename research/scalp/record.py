"""Record live Binance top-5 book (100 ms) and aggregated trades through the self-healing feed.

Usage: uv run python research/scalp/record.py <until_unix_seconds> [spot] [fut]
(default spot only: the scalper records futures itself, so REST fallback polling of futures
happens in one process and stays inside the rate limit.)
Writes research/scalp/live/<market>_<book|trades>_<YYYYmmddHH>.jsonl (UTC hour).
Each line: {"t": receive ms, "s": stream name, "d": payload, "src": "ws" | "rest"}.
"""

import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from feed import Feed  # noqa: E402

COINS = ["btcusdt", "ethusdt", "solusdt"]
OUT = Path(__file__).parent / "live"


class Writer:
    """Hourly JSONL files per market and kind, flushed about once a second."""

    def __init__(self, market: str) -> None:
        self.market = market
        self.files: dict[str, tuple[str, object]] = {}
        self.last_flush = 0.0
        OUT.mkdir(parents=True, exist_ok=True)

    def write(self, kind: str, stream: str, recv_ms: int, payload: dict, src: str = "ws") -> None:
        hour = time.strftime("%Y%m%d%H", time.gmtime(recv_ms / 1000))
        cur = self.files.get(kind)
        if cur is None or cur[0] != hour:
            if cur:
                cur[1].close()
            cur = (hour, (OUT / f"{self.market}_{kind}_{hour}.jsonl").open("a", encoding="utf-8"))
            self.files[kind] = cur
        cur[1].write(json.dumps({"t": recv_ms, "s": stream, "d": payload, "src": src}, separators=(",", ":")) + "\n")
        now = time.time()
        if now - self.last_flush > 1:
            for _, h in self.files.values():
                h.flush()
            self.last_flush = now

    def book(self, sym: str, recv_ms: int, p: dict) -> None:
        self.write("book", f"{sym.lower()}@depth5@100ms", recv_ms, p)

    def trade(self, sym: str, recv_ms: int, p: dict) -> None:
        self.write("trades", f"{sym.lower()}@aggTrade", recv_ms, p)


async def main() -> None:
    until = float(sys.argv[1])
    markets = sys.argv[2:] or ["spot"]
    feeds = []
    for m in markets:
        w = Writer(m)
        feeds.append(Feed(m, COINS, w.book, w.trade, until))
    await asyncio.gather(*(f.run() for f in feeds))
    for f in feeds:
        print(f.market, dict(f.stats), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
