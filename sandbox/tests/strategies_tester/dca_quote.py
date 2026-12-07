from pt_sdk import Context, Strategy


class DcaQuote(Strategy):
    params = {"every": 24}  # noqa: RUF012
    warmup = 1

    def on_candle(self, ctx: Context) -> None:
        ctx.state["bars"] = ctx.state.get("bars", 0) + 1
        if ctx.state["bars"] % self.p.every == 0:
            ctx.buy(quote=50)
