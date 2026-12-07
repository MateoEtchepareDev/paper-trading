from pt_sdk import Context, Strategy


class QuoteSell(Strategy):
    warmup = 1

    def on_candle(self, ctx: Context) -> None:
        ctx.sell(quote=10)
