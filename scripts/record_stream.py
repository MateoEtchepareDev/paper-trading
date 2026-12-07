"""Record live Binance public book and trade events to a JSONL file.

Usage: uv run python scripts/record_stream.py BTCUSDT 60 <out.jsonl>
"""

import argparse
import asyncio
import json
import time
from collections import Counter
from pathlib import Path

from papertrading.adapters.outbound.market_data.ccxt_stream import CcxtBinanceStream
from papertrading.adapters.outbound.market_data.replay_stream import encode_event
from papertrading.application.ports import StreamEvent


async def _collect(stream: CcxtBinanceStream, seconds: float) -> list[StreamEvent]:
    events: list[StreamEvent] = []
    iterator = stream.events().__aiter__()
    deadline = time.monotonic() + seconds
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            events.append(await asyncio.wait_for(iterator.__anext__(), timeout=remaining))
        except TimeoutError:
            break
    return events


async def record(symbol: str, seconds: float, out: Path) -> Counter[str]:
    stream = CcxtBinanceStream()
    await stream.subscribe(symbol)
    try:
        events = await _collect(stream, seconds)
    finally:
        await stream.close()
    out.parent.mkdir(parents=True, exist_ok=True)
    counts: Counter[str] = Counter()
    with out.open("w", encoding="utf-8") as handle:
        for event in events:
            kind = type(event).__name__
            counts[kind] += 1
            handle.write(json.dumps(encode_event(event), separators=(",", ":")))
            handle.write("\n")
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("symbol")
    parser.add_argument("seconds", type=float)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    counts = asyncio.run(record(args.symbol, args.seconds, args.out))
    size = args.out.stat().st_size
    print(f"wrote {args.out} ({size} bytes): {dict(counts)}")


if __name__ == "__main__":
    main()
