"""H8 SMA ensemble with volatility targeting (spot, long only, 4h candles).

Signal: over all pairs (f, s) with f in (10, 20, 50, 100), s in (50, 100, 200, 400), f < s,
the fraction of pairs where SMA(close, f) > SMA(close, s). Range 0..1 (13 pairs).
Vol scale: min(1, tv / realised vol), realised vol = stdev of the last 180 close-to-close
returns, annualised with sqrt(2190) (4h candles per year).
Target share of equity = signal * vol scale. Rebalance only when the target differs from the
held share by more than 0.1 (absolute), to save fees.
"""

from decimal import Decimal

import numpy as np

from pt_sdk import Context, Strategy

FAST = (10, 20, 50, 100)
SLOW = (50, 100, 200, 400)
PAIRS = [(f, s) for f in FAST for s in SLOW if f < s]
ANN = np.sqrt(2190)


class EnsSmaVT(Strategy):
    params = {"tv": 0.5}  # noqa: RUF012
    warmup = 400

    def fit(self, ctx: Context, amount: float) -> str:
        step = ctx.symbol.step
        q = (Decimal(repr(float(amount))) // step) * step
        return str(q) if q >= ctx.symbol.min_qty else ""

    def on_candle(self, ctx: Context) -> None:
        px = ctx.close[-1]
        hits = 0
        for f, s in PAIRS:
            if ctx.close[-f:].mean() > ctx.close[-s:].mean():
                hits += 1
        signal = hits / len(PAIRS)

        rets = np.diff(ctx.close[-181:]) / ctx.close[-181:-1]
        vol = float(rets.std() * ANN)
        vol_scale = min(1.0, self.p.tv / vol) if vol > 0 else 1.0
        want = signal * vol_scale

        pos = float(ctx.position)
        held = pos * px / ctx.equity
        if abs(want - held) <= 0.1:
            return
        delta = (want - held) * ctx.equity
        if delta > 0:
            spend = min(delta, ctx.cash * 0.95)
            if spend >= float(ctx.symbol.min_notional) * 1.5:
                ctx.buy(quote=round(spend, 2))
        else:
            q = self.fit(ctx, min(pos, -delta / px))
            if q:
                ctx.sell(quantity=q)
