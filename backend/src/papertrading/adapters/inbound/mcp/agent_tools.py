"""Agent-mode tools (F30): get_briefing, the compact text a model reads before it reasons about a
market. The text is the same one the REST route returns; the structured part carries its values."""

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult

from papertrading.adapters.inbound.mcp.tools import _text, reports_failures, tool_errors
from papertrading.application.briefing import DEFAULT_MAX_TOKENS, BriefingService


class BriefingTools:
    def __init__(self, briefing: BriefingService) -> None:
        self._briefing = briefing

    def register(self, server: FastMCP) -> None:
        server.add_tool(
            self.get_briefing,
            name="get_briefing",
            description="Compact market briefing for 1 to 3 symbols: trend per timeframe, RSI, "
            "MACD, ATR, volume, the book summary (walls, spread), the last closes, prior day and "
            "7-day levels, and the paper account (wallet, position, open orders) when account is "
            "true. timeframe is the shortest timeframe shown (default 15m): it gets its own trend, "
            "RSI, volume and last closes, and 1h, 4h and 1d are always added; for 15m values use "
            "timeframe=15m. Built from closed candles and the live book, so the same inputs give "
            "the same text. detail (candles, book, trades, orders) returns one section in full. "
            "max_tokens sets the budget (300 to 6000, default 2500); sections are cut in a fixed "
            "order and the cut is noted on the last line.",
        )

    @reports_failures
    async def get_briefing(
        self,
        symbols: list[str],
        timeframe: str = "15m",
        account: bool = True,
        detail: str | None = None,
        max_tokens: int = DEFAULT_MAX_TOKENS,
    ) -> CallToolResult:
        with tool_errors():
            result = await self._briefing.briefing(symbols, timeframe, account, detail, max_tokens)
        payload = result.payload()
        return _text(str(payload["text"]), payload)
