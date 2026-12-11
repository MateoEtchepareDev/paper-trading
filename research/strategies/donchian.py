"""H2 Donchian breakout: buy a close above the prior N-candle high, exit below the M-candle low.

Hypothesis: breakouts to new highs start trends in crypto (turtle-style); the exit channel is
shorter so losers are cut fast.
"""

from pt_sdk import Context, Strategy


class Donchian(Strategy):
    params = {"entry": 20, "exit": 10, "risk_pct": 95.0}  # noqa: RUF012
    warmup = 60

    def on_candle(self, ctx: Context) -> None:
        px = ctx.close[-1]
        hi = ctx.high[-self.p.entry - 1 : -1].max()
        lo = ctx.low[-self.p.exit - 1 : -1].min()
        if ctx.position == 0 and px > hi:
            ctx.buy(percent=self.p.risk_pct)
        elif ctx.position > 0 and px < lo:
            ctx.sell(percent=100)
