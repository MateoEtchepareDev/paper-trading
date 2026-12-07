from pt_sdk import Context, Strategy


class StateLog(Strategy):
    warmup = 0

    def on_candle(self, ctx: Context) -> None:
        ctx.state["bars"] = ctx.state.get("bars", 0) + 1
        ctx.log(f"bar {ctx.state['bars']}")
        if ctx.state["bars"] == 250:
            ctx.buy(quote=10)
