import os

from pt_sdk import Context, Strategy


class ImportOs(Strategy):
    def on_candle(self, ctx: Context) -> None:
        ctx.log(os.getcwd())
