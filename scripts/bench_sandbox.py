"""Measure sandbox round trips: prints candles_per_second=<n>."""

import argparse
import asyncio
import os
import time

from papertrading.adapters.outbound.sandbox.client import SandboxClient
from pt_protocol.messages import Candle

HOUR_MS = 3_600_000
DEFAULT_ADDRESS = "unix:/run/pt/sandbox.sock"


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
                portfolio={},
            )
        )
    return candles


async def run_round_trips(address: str, candles: list[Candle]) -> float:
    client = SandboxClient(address)
    await client.open("bench", "echo", {})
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
    args = parser.parse_args()
    candles = make_candles(args.candles)
    elapsed = asyncio.run(run_round_trips(args.address, candles))
    print(f"candles={len(candles)} seconds={elapsed:.3f}")
    print(f"candles_per_second={int(len(candles) / elapsed)}")


if __name__ == "__main__":
    main()
