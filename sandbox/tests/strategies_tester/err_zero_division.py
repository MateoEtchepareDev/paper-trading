# ruff: noqa
# pyright: reportMissingImports=false, reportAttributeAccessIssue=false, reportUndefinedVariable=false, reportUnusedImport=false, reportGeneralTypeIssues=false, reportCallIssue=false, reportArgumentType=false, reportIndexIssue=false, reportUnusedVariable=false
from pt_sdk import Context, Strategy


class DivZero(Strategy):
    warmup = 0

    def on_candle(self, ctx: Context) -> None:
        ctx.state["n"] = ctx.state.get("n", 0) + 1
        ratio = 1 / (ctx.state["n"] - 5)  # MARK_DIV
        if ratio > 0:
            ctx.buy(percent=10)
