# ruff: noqa
# pyright: reportMissingImports=false, reportAttributeAccessIssue=false, reportUndefinedVariable=false, reportUnusedImport=false, reportGeneralTypeIssues=false, reportCallIssue=false, reportArgumentType=false, reportIndexIssue=false, reportUnusedVariable=false
from pt_sdk import Context, Strategy


class TwoSizes(Strategy):
    warmup = 0

    def on_candle(self, ctx: Context) -> None:
        ctx.buy(quantity=1, percent=50)  # MARK_ORDER
