"""Seeded, realistic-looking candles for the F30 tests. Not market data: the same seed always gives
the same series, so the references in the tests can be recomputed exactly."""

import numpy as np

from papertrading.domain.models import Candle

STEP_MS = 900_000
START_MS = 1_700_000_000_000


def arrays(count: int, seed: int = 30, start: float = 60_000.0) -> dict[str, np.ndarray]:
    rng = np.random.default_rng(seed)
    returns = rng.normal(0.0002, 0.004, count)
    close = start * np.exp(np.cumsum(returns))
    open_ = np.concatenate([[start], close[:-1]])
    spread = np.abs(rng.normal(0.0, 0.003, count))
    high = np.maximum(open_, close) * (1 + spread)
    low = np.minimum(open_, close) * (1 - spread)
    volume = rng.lognormal(mean=3.0, sigma=0.5, size=count)
    return {"o": open_, "h": high, "l": low, "c": close, "v": volume}


def candles(count: int, seed: int = 30, step_ms: int = STEP_MS) -> list[Candle]:
    data = arrays(count, seed)
    return [
        Candle(
            t=START_MS + i * step_ms,
            o=float(data["o"][i]),
            h=float(data["h"][i]),
            l=float(data["l"][i]),
            c=float(data["c"][i]),
            v=float(data["v"][i]),
        )
        for i in range(count)
    ]
