"""Moving-average crossover: buy when the fast average is above the slow one, sell when below."""

from pt_sdk import Context, Strategy


class SmaCross(Strategy):
    params = {"fast": 10, "slow": 30, "risk_pct": 95.0}  # noqa: RUF012 - plain dict defaults are the documented format
    warmup = 30

    def on_candle(self, ctx: Context) -> None:
        fast = ctx.close[-self.p.fast :].mean()
        slow = ctx.close[-self.p.slow :].mean()
        if fast > slow and ctx.position == 0:
            ctx.buy(percent=self.p.risk_pct)
        elif fast < slow and ctx.position > 0:
            ctx.sell(percent=100)
