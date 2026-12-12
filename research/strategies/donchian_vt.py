"""H5 volatility targeting on the H2 breakout (spot, long only).

Signal: in on a close above the prior `entry`-candle high, out on a close below the prior
`exit`-candle low. While in, hold a share of equity equal to min(max_frac, target / realised
volatility), the volatility from the last `vol_n` daily log returns, annualised with 365 days.
Resize only when the wanted share differs from the held share by more than `resize` of it.
Hypothesis: smaller bets in wild markets cut the drawdowns that hurt H2 most.
"""

from decimal import ROUND_DOWN, Decimal

import numpy as np

from pt_sdk import Context, Strategy


class DonchianVT(Strategy):
    params = {  # noqa: RUF012
        "entry": 20,
        "exit": 10,
        "target": 0.40,
        "vol_n": 30,
        "resize": 0.25,
        "max_frac": 0.95,
    }
    warmup = 60

    def fit(self, ctx: Context, amount: float) -> str:
        q = Decimal(repr(float(amount))).quantize(ctx.symbol.step, rounding=ROUND_DOWN)
        return str(q) if q >= ctx.symbol.min_qty else ""

    def on_candle(self, ctx: Context) -> None:
        px = ctx.close[-1]
        hi = ctx.high[-self.p.entry - 1 : -1].max()
        lo = ctx.low[-self.p.exit - 1 : -1].min()
        pos = float(ctx.position)
        if pos > 0 and px < lo:
            q = self.fit(ctx, pos + 1e-12)
            if q:
                ctx.sell(quantity=q)
            ctx.state["in"] = False
            return
        if pos == 0 and px > hi:
            ctx.state["in"] = True
        if not ctx.state.get("in"):
            return
        rets = np.diff(np.log(ctx.close[-self.p.vol_n - 1 :]))
        vol = float(rets.std() * np.sqrt(365))
        want = min(self.p.max_frac, self.p.target / vol) if vol > 0 else self.p.max_frac
        held = pos * px / ctx.equity
        if abs(want - held) <= self.p.resize * want:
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
