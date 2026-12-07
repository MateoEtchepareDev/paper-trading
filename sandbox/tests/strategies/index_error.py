from pt_sdk import Context, Strategy


class IndexError_(Strategy):
    warmup = 1

    def on_candle(self, ctx: Context) -> None:
        previous = ctx.close[-2]
        ctx.log(previous)
