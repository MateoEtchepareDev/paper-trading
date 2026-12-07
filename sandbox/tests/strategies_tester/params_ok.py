from pt_sdk import Context, Strategy


class ParamsOk(Strategy):
    params = {"fast": 10, "ratio": 0.5}  # noqa: RUF012
    warmup = 1

    def on_candle(self, ctx: Context) -> None:
        if self.p.fast > 0 and ctx.position == 0:
            ctx.buy(percent=self.p.ratio)
