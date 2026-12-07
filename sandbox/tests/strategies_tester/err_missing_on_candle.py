# ruff: noqa
# pyright: reportMissingImports=false, reportAttributeAccessIssue=false, reportUndefinedVariable=false, reportUnusedImport=false, reportGeneralTypeIssues=false, reportCallIssue=false, reportArgumentType=false, reportIndexIssue=false, reportUnusedVariable=false
from pt_sdk import Context, Strategy


class NoOnCandle(Strategy):
    params = {"fast": 10}

    def on_start(self, ctx: Context) -> None:
        ctx.log("started")
