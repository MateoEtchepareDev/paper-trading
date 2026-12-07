# ruff: noqa
# pyright: reportMissingImports=false, reportAttributeAccessIssue=false, reportUndefinedVariable=false, reportUnusedImport=false, reportGeneralTypeIssues=false, reportCallIssue=false, reportArgumentType=false, reportIndexIssue=false, reportUnusedVariable=false
from pt_sdk import Context, Strategy


class TypoAttr(Strategy):
    warmup = 1

    def on_candle(self, ctx: Context) -> None:
        last = ctx.closee[-1]  # MARK_TYPO
        if last > 0:
            ctx.buy(percent=10)
