from pt_sdk import Context, Strategy


class EmaMomentum(Strategy):
    params = {"fast": 12, "slow": 26, "risk_pct": 95.0}  # noqa: RUF012
    warmup = 30

    def on_candle(self, ctx: Context) -> None:
        close = ctx.df()["close"]
        fast = close.ewm(span=self.p.fast, adjust=False).mean().iloc[-1]
        slow = close.ewm(span=self.p.slow, adjust=False).mean().iloc[-1]
        if fast > slow and ctx.position == 0:
            ctx.buy(percent=self.p.risk_pct)
        elif fast < slow and ctx.position > 0:
            ctx.sell(percent=100)
