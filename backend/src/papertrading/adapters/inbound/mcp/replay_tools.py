"""Bar replay (F27) as MCP tools: start, status, step, jump, bars, place_order, cancel_order and
stop. Each call returns the session state after it; stop saves the run."""

from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult

from papertrading.adapters.inbound.mcp.formatters import fmt_num
from papertrading.adapters.inbound.mcp.tools import _text, reports_failures, tool_errors
from papertrading.application.replay import ReplayRequest, ReplayService, ReplayView, StopView
from papertrading.application.runs import finite_decimal
from papertrading.application.times import parse_time
from papertrading.domain.errors import fmt_decimal


def view_text(view: ReplayView) -> str:
    row = view.row
    when = "before the first bar" if view.time is None else f"at bar {view.revealed}/{view.total}"
    balances = ", ".join(
        f"{b.asset} free {fmt_decimal(b.free)} locked {fmt_decimal(b.locked)}"
        for b in view.balances
    )
    equity = "n/a" if view.equity is None else fmt_decimal(view.equity)
    end = " The stored range is over." if view.at_end else ""
    return (
        f"Replay {row.replay_id} {row.status} on {row.symbol} {row.timeframe}, {when}. "
        f"Balances: {balances or 'none'}. Equity {equity} {view.quote_asset}, "
        f"{len(view.open_orders)} open order(s), {view.fills} fill(s).{end}"
    )


class ReplayTools:
    def __init__(self, replay: ReplayService) -> None:
        self._replay = replay

    def register(self, server: FastMCP) -> None:
        server.add_tool(
            self.replay_start,
            name="replay_start",
            description="Start a bar replay on stored candles: the bars of [start, end) are "
            "revealed one at a time from `at` (default: start). Funds a virtual wallet with "
            "initial_quote. Nothing after the cursor is ever shown. Download the candles first "
            "if they are missing.",
        )
        server.add_tool(
            self.replay_status,
            name="replay_status",
            description="Cursor, wallet balances, open orders, equity and fills of a replay.",
        )
        server.add_tool(
            self.replay_step,
            name="replay_step",
            description="Reveal the next n bars (1 to 500) and run the matcher on them. Orders "
            "placed at the cursor can first fill on the next bar.",
        )
        server.add_tool(
            self.replay_jump,
            name="replay_jump",
            description="Reveal bars up to a time (ms or ISO date). Going back is refused: start "
            "a new replay to see an earlier part again.",
        )
        server.add_tool(
            self.replay_bars,
            name="replay_bars",
            description="The last `limit` revealed bars (up to 200), optionally up to time `to`, "
            "with indicators computed from the revealed bars only: sma, ema, rsi with a period, "
            "e.g. sma20, ema9, rsi14.",
        )
        server.add_tool(
            self.replay_place_order,
            name="replay_place_order",
            description="Place a paper order at the cursor, with the same fields as a strategy "
            "order (side, type, quantity, price...). It fills on the next revealed bar.",
        )
        server.add_tool(
            self.replay_cancel_order,
            name="replay_cancel_order",
            description="Cancel an open order of a replay.",
        )
        server.add_tool(
            self.replay_stop,
            name="replay_stop",
            description="Stop a replay: cancel its open orders at the cursor and save the run "
            "(kind replay, not an attempt). A stopped replay can only be read.",
        )

    @reports_failures
    async def replay_start(
        self,
        symbol: str,
        timeframe: str,
        start: str | int,
        end: str | int,
        initial_quote: float = 10000.0,
        at: str | int | None = None,
        bar_magnifier: bool = False,
    ) -> CallToolResult:
        with tool_errors():
            view = await self._replay.start(
                ReplayRequest(
                    symbol=symbol,
                    timeframe=timeframe,
                    start=parse_time(start, "start"),
                    end=parse_time(end, "end"),
                    initial_quote=finite_decimal("initial_quote", initial_quote),
                    at=None if at is None else parse_time(at, "at"),
                    bar_magnifier=bar_magnifier,
                )
            )
        return _text(view_text(view), view.to_dict())

    @reports_failures
    async def replay_status(self, replay_id: str) -> CallToolResult:
        with tool_errors():
            view = await self._replay.status(replay_id)
        return _text(view_text(view), view.to_dict())

    @reports_failures
    async def replay_step(self, replay_id: str, n: int = 1) -> CallToolResult:
        with tool_errors():
            view = await self._replay.step(replay_id, n)
        return _text(view_text(view), view.to_dict())

    @reports_failures
    async def replay_jump(self, replay_id: str, time: str | int) -> CallToolResult:
        with tool_errors():
            view = await self._replay.jump(replay_id, parse_time(time, "time"))
        return _text(view_text(view), view.to_dict())

    @reports_failures
    async def replay_bars(
        self,
        replay_id: str,
        limit: int = 50,
        to: str | int | None = None,
        indicators: list[str] | None = None,
    ) -> CallToolResult:
        with tool_errors():
            view = await self._replay.bars(
                replay_id,
                limit,
                None if to is None else parse_time(to, "to"),
                indicators or [],
            )
        lines = [view_text(view.view)]
        lines.extend(f"{name}: {fmt_num(value, 2)}" for name, value in view.indicators.items())
        return _text("\n".join(lines), view.to_dict())

    @reports_failures
    async def replay_place_order(self, replay_id: str, order: dict[str, Any]) -> CallToolResult:
        with tool_errors():
            placed = await self._replay.place_order(replay_id, order)
        text = f"Order {placed.order.order_id} placed. {view_text(placed.view)}"
        return _text(text, placed.to_dict())

    @reports_failures
    async def replay_cancel_order(self, replay_id: str, order_id: int) -> CallToolResult:
        with tool_errors():
            view = await self._replay.cancel_order(replay_id, order_id)
        return _text(f"Order {order_id} cancelled. {view_text(view)}", view.to_dict())

    @reports_failures
    async def replay_stop(self, replay_id: str) -> CallToolResult:
        with tool_errors():
            stopped: StopView = await self._replay.stop(replay_id)
        text = (
            f"{view_text(stopped.view)} Saved run {stopped.record.run_id} (kind replay, not an "
            "attempt)."
        )
        return _text(text, stopped.to_dict())
