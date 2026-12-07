"""Shared helpers for the sandbox tests: generated candles, a symbol and example paths."""

import math
from pathlib import Path
from typing import Any

from pt_protocol.messages import Candle

ROOT = Path(__file__).resolve().parents[2]
STRATEGIES_DIR = Path(__file__).resolve().parent / "strategies"
EXAMPLES_DIR = ROOT / "examples"
GUIDE_PATH = ROOT / "backend" / "src" / "papertrading" / "guide" / "strategy_guide.md"
HOUR_MS = 3_600_000
SYMBOL: dict[str, Any] = {
    "base": "BTC",
    "quote": "USDT",
    "tick": "0.01",
    "step": "0.00001",
    "min_qty": "0.00001",
    "min_notional": "5",
}


def portfolio(position: float = 0.0, cash: float = 1000.0) -> dict[str, Any]:
    return {
        "position": position,
        "cash": cash,
        "equity": cash,
        "open_orders": [],
        "fills": [],
        "rejected": [],
    }


def generated_candles(count: int, start: int = 0) -> list[Candle]:
    candles: list[Candle] = []
    for index in range(start, start + count):
        close = 100.0 + 10.0 * math.sin(index / 20) + index * 0.01
        candles.append(
            Candle(
                t=index * HOUR_MS,
                o=close - 0.2,
                h=close + 1.0,
                l=close - 1.0,
                c=close,
                v=10.0,
                portfolio=portfolio(),
            )
        )
    return candles


def warmup_rows(count: int) -> list[dict[str, Any]]:
    return [
        {"t": c.t, "o": c.o, "h": c.h, "l": c.l, "c": c.c, "v": c.v}
        for c in generated_candles(count, start=-count)
    ]


def strategy_source(name: str) -> str:
    return (STRATEGIES_DIR / f"{name}.py").read_text(encoding="utf-8")
