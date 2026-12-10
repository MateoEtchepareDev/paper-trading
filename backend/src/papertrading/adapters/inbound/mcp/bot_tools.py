"""The preset bots (F21) as MCP tools: list_bots, preview_bot, backtest_bot and start_bot.

The live side (get_live, stop_live) is the same as for any live run. Results are short lines; the
structured part carries the same numbers."""

from decimal import Decimal, InvalidOperation
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult

from papertrading.adapters.inbound.mcp.formatters import backtest_summary
from papertrading.adapters.inbound.mcp.tools import (
    ToolFailure,
    _run_dict,
    _text,
    reports_failures,
    tool_errors,
)
from papertrading.application.bots import (
    BotService,
    describe_bots,
    numbers_dict,
    rebalance_numbers,
    run_numbers,
)
from papertrading.application.runs import finite_decimal
from papertrading.application.times import parse_time
from papertrading.bots.numbers import DcaNumbers, FuturesGridNumbers, GridNumbers
from papertrading.bots.params import BOT_TYPES, FUNDING_ARB, FUTURES_GRID, GRID, REBALANCE
from papertrading.domain.agent.session import LLM
from papertrading.domain.errors import fmt_decimal, shape_error
from papertrading.domain.live.risk import RiskStops


def _decimal(name: str, value: str | None) -> Decimal | None:
    if value is None:
        return None
    try:
        parsed = Decimal(value)
    except (InvalidOperation, ValueError):
        raise ToolFailure(
            shape_error(name, f"{name} must be a number, got {value!r}").info
        ) from None
    if not parsed.is_finite():
        raise ToolFailure(shape_error(name, f"{name} must be a finite number").info)
    return parsed


def _bot_name(bot: str) -> str:
    if bot not in BOT_TYPES:
        raise ToolFailure(
            shape_error("bot", f"bot must be one of {', '.join(BOT_TYPES)}, got {bot!r}").info
        )
    return bot


def numbers_line(
    bot: str, numbers: GridNumbers | DcaNumbers | FuturesGridNumbers, quote: str
) -> str:
    if isinstance(numbers, FuturesGridNumbers):
        liquidation = (
            "none" if numbers.liquidation_price is None else fmt_decimal(numbers.liquidation_price)
        )
        return (
            f"grid profit {fmt_decimal(numbers.grid_profit)} {quote}, floating "
            f"{fmt_decimal(numbers.floating_pnl)}, total {fmt_decimal(numbers.total_pnl)} "
            f"{quote}, APR {fmt_decimal(numbers.apr * 100)}%, matched "
            f"{numbers.matched_trades} trades, liquidation price {liquidation}"
        )
    if isinstance(numbers, GridNumbers):
        return (
            f"grid profit {fmt_decimal(numbers.grid_profit)} {quote}, floating "
            f"{fmt_decimal(numbers.floating_pnl)}, total {fmt_decimal(numbers.total_pnl)} "
            f"{quote}, APR {fmt_decimal(numbers.apr * 100)}%, matched "
            f"{numbers.matched_trades} trades"
        )
    average = "none" if numbers.average_entry is None else fmt_decimal(numbers.average_entry)
    return (
        f"rounds {numbers.rounds_completed}, average entry {average}, DCA orders in the open "
        f"round {numbers.dca_filled}, total {fmt_decimal(numbers.total_pnl)} {quote}"
    )


def funding_text(result: dict[str, Any]) -> str:
    numbers = result["bot_numbers"]
    if not numbers:
        return f"funding arbitrage backtest {result['state']}: no trade in this period"
    return (
        f"funding arbitrage backtest {result['state']}: {result['periods']} funding periods, "
        f"funding {numbers['funding_collected']}, basis {numbers['basis_pnl']}, fees "
        f"{numbers['fees']}, net {numbers['net']}, APR {numbers['apr']}"
    )


def funding_status_text(status: dict[str, Any]) -> str:
    numbers = status["bot_numbers"]
    return (
        f"funding arbitrage bot {status['bot_id']} on {status['symbol']}: {status['status']}, "
        f"quantity {status['quantity']}, investment {status['investment']} USDT, funding "
        f"{numbers['funding_collected']} over {status['funding_periods']} periods, net "
        f"{numbers['net']}, APR {numbers['apr']}"
    )


class BotTools:
    def __init__(self, bots: BotService) -> None:
        self._bots = bots

    def register(self, server: FastMCP) -> None:
        server.add_tool(
            self.list_bots,
            name="list_bots",
            description="The preset bots (grid, dca, rebalance, futures_grid) with their "
            "Binance-named "
            "parameters, ranges, defaults, units and hints. Use these names in preview_bot, "
            "backtest_bot and start_bot.",
        )
        server.add_tool(
            self.preview_bot,
            name="preview_bot",
            description="Check a bot's settings and show what it would place before any run: "
            "grid levels, profit per grid and the funds needed; DCA trigger prices and sizes. "
            "Nothing is saved or run. reference_price is the price to assume (default: the middle "
            "of the range).",
        )
        server.add_tool(
            self.backtest_bot,
            name="backtest_bot",
            description="Backtest a bot over stored candles with its settings. Counts as an "
            "attempt, like run_backtest. Returns the run summary and the bot numbers.",
        )
        server.add_tool(
            self.get_bot,
            name="get_bot",
            description="The state and numbers of a funding arbitrage bot (bot_id from start_bot "
            "with type funding_arb): its two legs, funding collected, APR, net and liquidation "
            "price.",
        )
        server.add_tool(
            self.stop_bot,
            name="stop_bot",
            description="End a funding arbitrage bot. By default both legs are closed and the "
            "funds released; close=false keeps the legs open and leaves the funds reserved.",
        )
        server.add_tool(
            self.start_bot,
            name="start_bot",
            description="Start a bot on live Binance prices with virtual money, the same way as "
            "start_live: the quote amount is reserved in the run's own wallet. Returns the run "
            "and the bot numbers; watch it with get_live.",
        )

    async def list_bots(self) -> CallToolResult:
        summaries = describe_bots()
        lines = []
        for summary in summaries:
            names = ", ".join(str(row["name"]) for row in summary.parameters)
            lines.append(f"{summary.bot} ({summary.reserved_name}): {names}")
        structured = {
            "bots": [
                {
                    "bot": summary.bot,
                    "reserved_name": summary.reserved_name,
                    "parameters": summary.parameters,
                }
                for summary in summaries
            ]
        }
        return _text("\n".join(lines), structured)

    @reports_failures
    async def preview_bot(
        self,
        bot: str,
        params: dict[str, Any],
        symbol: str = "",
        reference_price: str | None = None,
        prices: dict[str, str] | None = None,
    ) -> CallToolResult:
        with tool_errors():
            _bot_name(bot)
            if bot == REBALANCE:
                quoted = {k.upper(): Decimal(v) for k, v in (prices or {}).items()}
                rebalance = await self._bots.rebalance_preview(params, quoted or None)
                names = ", ".join(
                    f"{o['side']} {o['quantity']} {o['symbol']}" for o in rebalance["orders"]
                )
                return _text(f"rebalance initial orders: {names or 'none'}", rebalance)
            result = await self._bots.preview(
                bot, params, symbol.upper(), _decimal("reference_price", reference_price)
            )
        if bot == FUNDING_ARB:
            text = (
                f"funding arbitrage {result['symbol']}: 3-day rate {result['rate_3d']} "
                f"({result['direction'] or 'flat'}), APR {result['apr']}; quantity "
                f"{result['quantity']} at {result['reference_price']}, notional "
                f"{result['notional']}, buffer {result['buffer']} held back"
            )
        elif bot == FUTURES_GRID:
            text = (
                f"futures grid {symbol.upper()}: {len(result['levels'])} levels at "
                f"{result['leverage']}x, margin per level {result['margin_per_level']}, profit per "
                f"grid {result['profit_per_grid_gross']} gross, {result['profit_per_grid_net']} "
                f"net, initial position {result['initial_position']}"
            )
        elif bot == GRID:
            text = (
                f"grid {symbol.upper()}: {len(result['levels'])} levels, profit per grid "
                f"{result['profit_per_grid_gross']} gross, {result['profit_per_grid_net']} net, "
                f"funds needed {result['funds_needed']}"
            )
        else:
            text = (
                f"dca {symbol.upper()}: {len(result['dca_levels'])} DCA orders, base order "
                f"{result['base_order']}, most quote per round {result['round_quote_max']}"
            )
        warnings = result.get("warnings") or []
        if warnings:
            text += "; " + "; ".join(warnings)
        return _text(text, result)

    @reports_failures
    async def backtest_bot(
        self,
        bot: str,
        params: dict[str, Any],
        symbol: str = "",
        timeframe: str = "",
        start: str | int = 0,
        end: str | int = 0,
        initial_quote: float = 10000.0,
        bar_magnifier: bool = False,
    ) -> CallToolResult:
        with tool_errors():
            _bot_name(bot)
            if bot == REBALANCE:
                record, result = await self._bots.rebalance_backtest(
                    params, parse_time(start, "start"), parse_time(end, "end")
                )
                structured = _run_dict(record)
                structured["bot_numbers"] = {} if result is None else rebalance_numbers(result)
                text = backtest_summary(record)
                if result is not None:
                    numbers = rebalance_numbers(result)
                    text += (
                        f"; rebalance P&L {numbers['pnl']} {record.quote_asset} against "
                        f"buy-and-hold {numbers['pnl_vs_hold']}, {numbers['rebalances']} rebalances"
                    )
                return _text(text, structured)
            if bot == FUNDING_ARB:
                result = await self._bots.funding_backtest(
                    params, parse_time(start, "start"), parse_time(end, "end")
                )
                return _text(funding_text(result), result)
            record = await self._bots.backtest(
                bot,
                params,
                symbol.upper(),
                timeframe,
                parse_time(start, "start"),
                parse_time(end, "end"),
                finite_decimal("initial_quote", initial_quote),
                bar_magnifier=bar_magnifier,
            )
            base = await self._bots.base_asset(symbol.upper())
            numbers = run_numbers(bot, record, base, await self._bots.dust(symbol.upper()))
        structured = _run_dict(record)
        structured["bot_numbers"] = numbers_dict(numbers)
        text = f"{backtest_summary(record)}; {numbers_line(bot, numbers, record.quote_asset)}"
        return _text(text, structured)

    @reports_failures
    async def get_bot(self, bot_id: str) -> CallToolResult:
        with tool_errors():
            status = await self._bots.funding_status(bot_id)
            if status is None:
                raise ToolFailure(shape_error("bot_id", f"no funding arbitrage bot {bot_id}").info)
        return _text(funding_status_text(status), status)

    @reports_failures
    async def stop_bot(self, bot_id: str, close: bool = True) -> CallToolResult:
        with tool_errors():
            status = await self._bots.funding_stop(bot_id, close)
        return _text(funding_status_text(status), status)

    @reports_failures
    async def start_bot(
        self,
        bot: str,
        params: dict[str, Any],
        symbol: str = "",
        timeframe: str = "",
        quote: str = "0",
        stop_loss_pct: str | None = None,
        take_profit_pct: str | None = None,
        stop_below: str | None = None,
        stop_above: str | None = None,
    ) -> CallToolResult:
        with tool_errors():
            _bot_name(bot)
            if bot == REBALANCE:
                view = await self._bots.rebalance_start(params, by=LLM)
                config = view.record.config
                text = (
                    f"rebalance running as agent session {config.agent_id} on "
                    f"{', '.join(config.symbols)}, budget {fmt_decimal(config.start_value)} "
                    f"{config.quote_asset}"
                )
                numbers = await self._bots.rebalance_numbers(view)
                return _text(text, {"agent_id": config.agent_id, **numbers})
            stops = RiskStops(
                stop_loss_pct=_decimal("stop_loss_pct", stop_loss_pct),
                take_profit_pct=_decimal("take_profit_pct", take_profit_pct),
                stop_below=_decimal("stop_below", stop_below),
                stop_above=_decimal("stop_above", stop_above),
            )
            if bot == FUNDING_ARB:
                status = await self._bots.funding_start(params)
                return _text(funding_status_text(status), status)
            quote_value = _decimal("quote", quote) or Decimal(0)
            view = await self._bots.start(
                bot, params, symbol.upper(), timeframe, quote_value, stops
            )
            numbers = await self._bots.live_numbers_of(bot, view)
        config = view.record.config
        text = (
            f"bot {bot} running as live run {config.run_id} on {config.symbol}, reserved "
            f"{fmt_decimal(config.start_quote)} {config.quote_asset}; "
            f"{numbers_line(bot, numbers, config.quote_asset)}"
        )
        structured = {"run_id": config.run_id, "bot_numbers": numbers_dict(numbers)}
        return _text(text, structured)
