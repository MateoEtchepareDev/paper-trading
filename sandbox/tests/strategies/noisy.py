from pt_sdk import Context, Strategy


class Noisy(Strategy):
    warmup = 1

    def on_candle(self, ctx: Context) -> None:
        print("this line must not break the frame stream")
        ctx.log("kept")
