# ruff: noqa
# pyright: reportMissingImports=false, reportAttributeAccessIssue=false, reportUndefinedVariable=false, reportUnusedImport=false, reportGeneralTypeIssues=false, reportCallIssue=false, reportArgumentType=false, reportIndexIssue=false, reportUnusedVariable=false
import os  # MARK_IMPORT

from pt_sdk import Context, Strategy


class Env(Strategy):
    warmup = 0

    def on_candle(self, ctx: Context) -> None:
        os.getcwd()
