"""H4 Donchian long and short on USDⓈ-M futures at 1x.

Long on a close above the prior `entry`-candle high, close it below the prior `exit`-candle low.
Short on a close below the prior `entry`-candle low, close it above the prior `exit`-candle high.
Hypothesis: trends run both ways; the short side should earn in bear markets where H2 sat in cash.
"""

from decimal import ROUND_DOWN, Decimal

from pt_sdk import Context, Strategy


class DonchianLS(Strategy):
    params = {"entry": 20, "exit": 10, "frac": 0.95, "shorts": True}  # noqa: RUF012
    warmup = 60

    def qty(self, ctx: Context) -> str:
        raw = Decimal(str(ctx.equity * self.p.frac / ctx.close[-1]))
        q = raw.quantize(ctx.symbol.step, rounding=ROUND_DOWN)
        return str(q) if q >= ctx.symbol.min_qty else ""

    def on_candle(self, ctx: Context) -> None:
        px = ctx.close[-1]
        hi_in = ctx.high[-self.p.entry - 1 : -1].max()
        lo_in = ctx.low[-self.p.entry - 1 : -1].min()
        hi_out = ctx.high[-self.p.exit - 1 : -1].max()
        lo_out = ctx.low[-self.p.exit - 1 : -1].min()
        pos = float(ctx.position)
        if pos > 0 and px < lo_out:
            ctx.sell(percent=100, reduce_only=True)
            pos = 0.0
        elif pos < 0 and px > hi_out:
            ctx.buy(quantity=str(Decimal(str(-pos))), reduce_only=True)
            pos = 0.0
        if pos == 0:
            if px > hi_in:
                q = self.qty(ctx)
                if q:
                    ctx.buy(quantity=q)
            elif self.p.shorts and px < lo_in:
                q = self.qty(ctx)
                if q:
                    ctx.sell(quantity=q)
