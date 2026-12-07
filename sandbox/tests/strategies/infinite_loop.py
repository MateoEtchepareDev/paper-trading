from pt_sdk import Context, Strategy


class InfiniteLoop(Strategy):
    def on_candle(self, ctx: Context) -> None:
        while True:
            pass
