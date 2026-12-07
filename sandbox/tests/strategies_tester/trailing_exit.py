from pt_sdk import Context, Strategy


class TrailingExit(Strategy):
    params = {"trail_bps": 500, "activate_pct": 1.0}  # noqa: RUF012
    warmup = 2

    def on_candle(self, ctx: Context) -> None:
        if ctx.position == 0 and not ctx.open_orders:
            ctx.buy(percent=95)
        elif ctx.position > 0 and not ctx.open_orders:
            activation = float(ctx.close[-1]) * (1 + self.p.activate_pct / 100)
            ctx.sell(percent=100, trailing=self.p.trail_bps, stop=activation)
