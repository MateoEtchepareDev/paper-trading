import requests  # pyright: ignore[reportMissingImports]

from pt_sdk import Context, Strategy


class ImportThirdParty(Strategy):
    def on_candle(self, ctx: Context) -> None:
        ctx.log(requests)
