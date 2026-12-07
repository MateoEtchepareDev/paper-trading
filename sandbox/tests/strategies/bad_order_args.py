from pt_sdk import Context, Strategy


class BadOrderArgs(Strategy):
    warmup = 1

    def on_candle(self, ctx: Context) -> None:
        ctx.buy(quantity=1, percent=50)
