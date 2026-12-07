# ruff: noqa
# pyright: reportMissingImports=false, reportAttributeAccessIssue=false, reportUndefinedVariable=false, reportUnusedImport=false, reportGeneralTypeIssues=false, reportCallIssue=false, reportArgumentType=false, reportIndexIssue=false, reportUnusedVariable=false
import requests  # MARK_IMPORT

from pt_sdk import Context, Strategy


class Fetch(Strategy):
    warmup = 0

    def on_candle(self, ctx: Context) -> None:
        requests.get("http://example.com")
