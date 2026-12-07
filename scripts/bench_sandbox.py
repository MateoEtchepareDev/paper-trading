"""Measure sandbox round trips: prints candles_per_second=<n>.

Without --code-file it runs the built-in echo strategy (no child process). With --code-file it
runs that strategy source (use "-" to read it from stdin) in a sandbox child process.
"""

import argparse
import asyncio
import os
import sys
import time
from typing import Any

from papertrading.adapters.outbound.sandbox.client import SandboxClient
from pt_protocol.messages import Candle

HOUR_MS = 3_600_000
DEFAULT_ADDRESS = "unix:/run/pt/sandbox.sock"
SYMBOL: dict[str, Any] = {
    "base": "BTC",
    "quote": "USDT",
    "tick": "0.01",
    "step": "0.00001",
    "min_qty": "0.00001",
    "min_notional": "5",
}


def make_candles(count: int) -> list[Candle]:
    candles: list[Candle] = []
    for index in range(count):
        price = 100.0 + (index % 50)
        candles.append(
            Candle(
                t=index * HOUR_MS,
                o=price,
                h=price + 1.0,
                l=price - 1.0,
                c=price + 0.5,
                v=10.0,
                portfolio={"position": 0.0, "cash": 1000.0, "equity": 1000.0},
            )
        )
    return candles


async def run_round_trips(address: str, code: str, candles: list[Candle]) -> float:
    client = SandboxClient(address)
    await client.open("bench", code, {}, symbol=SYMBOL)
    try:
        start = time.perf_counter()
        for candle in candles:
            await client.send_candle(candle)
        return time.perf_counter() - start
    finally:
        await client.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark sandbox candle round trips")
    parser.add_argument("--address", default=os.environ.get("PT_SANDBOX_ADDRESS", DEFAULT_ADDRESS))
    parser.add_argument("--candles", type=int, default=20_000)
    parser.add_argument(
        "--code-file",
        help='strategy source file, or "-" for stdin; default runs the built-in echo',
    )
    args = parser.parse_args()
    code = _read_code(args.code_file)
    candles = make_candles(args.candles)
    elapsed = asyncio.run(run_round_trips(args.address, code, candles))
    print(f"candles={len(candles)} seconds={elapsed:.3f}")
    print(f"candles_per_second={int(len(candles) / elapsed)}")


def _read_code(path: str | None) -> str:
    if path is None:
        return "builtin:echo"
    if path == "-":
        return sys.stdin.read()
    with open(path, encoding="utf-8") as handle:
        return handle.read()


if __name__ == "__main__":
    main()
