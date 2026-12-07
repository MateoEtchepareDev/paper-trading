from pt_sdk import Context, Strategy


class Spin(Strategy):
    warmup = 0

    def on_candle(self, ctx: Context) -> None:
        while True:  # MARK_LOOP
            pass
