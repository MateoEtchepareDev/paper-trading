from pt_sdk import Context, Strategy


class PrintNoise(Strategy):
    warmup = 0

    def on_candle(self, ctx: Context) -> None:
        print("debug candle", ctx.time)
        print("x" * 5000)
        ctx.state["n"] = ctx.state.get("n", 0) + 1
        if ctx.state["n"] == 3:
            ctx.buy(quote=10)
