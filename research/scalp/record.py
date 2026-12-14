"""Record live Binance top-5 book (100 ms) and aggregated trades, spot and USDⓈ-M futures.

Usage: uv run python research/scalp/record.py <until_unix_seconds>
Writes research/scalp/live/<market>_<YYYYmmddHH>.jsonl (one file per market per UTC hour).
Each line: {"t": local receive ms, "s": stream name, "d": payload}. Reconnects on errors.
"""

import asyncio
import json
import sys
import time
from pathlib import Path

import websockets

COINS = ["btcusdt", "ethusdt", "solusdt"]
# Binance splits USDⓈ-M streams: book on /public, trades on /market. One connection per kind.
URLS = {
    ("spot", "depth5@100ms"): "wss://stream.binance.com:9443/stream?streams=",
    ("spot", "aggTrade"): "wss://stream.binance.com:9443/stream?streams=",
    ("fut", "depth5@100ms"): "wss://fstream.binance.com/public/stream?streams=",
    ("fut", "aggTrade"): "wss://fstream.binance.com/market/stream?streams=",
}
OUT = Path(__file__).parent / "live"


async def run(market: str, kind: str, until: float) -> None:
    streams = "/".join(f"{c}@{kind}" for c in COINS)
    url = URLS[(market, kind)] + streams
    tag = "book" if kind.startswith("depth") else "trades"
    last_flush = 0.0
    OUT.mkdir(parents=True, exist_ok=True)
    while time.time() < until:
        try:
            async with websockets.connect(url, ping_interval=20, max_size=2**22) as ws:
                hour, handle = "", None
                while time.time() < until:
                    raw = await asyncio.wait_for(ws.recv(), timeout=30)
                    now = time.time()
                    h = time.strftime("%Y%m%d%H", time.gmtime(now))
                    if h != hour:
                        if handle:
                            handle.close()
                        handle = (OUT / f"{market}_{tag}_{h}.jsonl").open("a", encoding="utf-8")
                        hour = h
                    msg = json.loads(raw)
                    handle.write(
                        json.dumps({"t": int(now * 1000), "s": msg["stream"], "d": msg["data"]},
                                   separators=(",", ":")) + "\n")
                    if now - last_flush > 1:
                        handle.flush()
                        last_flush = now
                if handle:
                    handle.close()
        except Exception as exc:  # reconnect on anything
            print(f"{market} {kind}: {type(exc).__name__}: {exc}; reconnecting", flush=True)
            await asyncio.sleep(2)


async def main() -> None:
    until = float(sys.argv[1])
    await asyncio.gather(*(run(m, k, until) for m, k in URLS))


if __name__ == "__main__":
    asyncio.run(main())
