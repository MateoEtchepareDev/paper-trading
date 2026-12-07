from pt_sdk import Context, Strategy


class WithParams(Strategy):
    params = {"fast": 10, "ratio": 0.5, "label": "x"}  # noqa: RUF012 - plain dict defaults are the documented format
    warmup = 1

    def on_candle(self, ctx: Context) -> None:
        ctx.log(self.p.fast)
