"""F21: the preset bots as one service. Preview, backtest and live start go through the same use
cases as a strategy (attempts, holdout, reserved wallet, recovery); the bot numbers come from the
run's fills."""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any

from papertrading.application.agents import AgentService, AgentView
from papertrading.application.agents import StartRequest as AgentStartRequest
from papertrading.application.funding_arb_live import FundingArbLive
from papertrading.application.live_control import LiveControl, RunView, StartRequest
from papertrading.application.market_data import MarketDataService
from papertrading.application.ports import TIMEFRAME_MS, DecisionRecord
from papertrading.application.run_backtest import DAY_MS, DAYS_PER_YEAR, RunBacktest
from papertrading.application.runs import BacktestRequest, RunRecord
from papertrading.application.strategies import SaveResult, StrategyService
from papertrading.application.tickers import TICKER_TTL_MS, TickerService
from papertrading.bots.dca import DCA_CODE, dca_levels
from papertrading.bots.funding_arb import (
    POSITIVE_CARRY,
    FundingArbSettings,
    apr,
    build_steps,
    direction_of,
    history_rates,
    simulate_hedge,
    size_position,
)
from papertrading.bots.funding_arb import SimResult as FundingResult
from papertrading.bots.futures_grid import FUTURES_GRID_CODE, futures_grid_preview
from papertrading.bots.grid import GRID_CODE, grid_preview
from papertrading.bots.numbers import (
    DcaNumbers,
    FuturesGridNumbers,
    GridNumbers,
    dca_numbers,
    futures_grid_numbers,
    grid_numbers,
)
from papertrading.bots.params import (
    BOT_TYPES,
    DCA,
    FUNDING_ARB,
    FUTURES_GRID,
    GRID,
    REBALANCE,
    specs_for,
    strategy_params,
    validate_bot_params,
)
from papertrading.bots.rebalance import (
    Setup,
    SimResult,
    SimSettings,
    align,
    held_value,
    plan_rebalance,
    setup_from_json,
    setup_from_params,
    setup_to_json,
    simulate,
)
from papertrading.domain.agent.session import DRIVER_REBALANCE, PERSON
from papertrading.domain.errors import DomainError, ErrorInfo, fmt_decimal
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.guard.warnings import Notice
from papertrading.domain.live.risk import RiskStops
from papertrading.domain.market.stocks import VENUE_YAHOO, live_refusal
from papertrading.domain.metrics.report import MetricsInput, compute_metrics
from papertrading.domain.metrics.returns import pct_change
from papertrading.domain.models import Candle

CODE_BY_BOT = {GRID: GRID_CODE, DCA: DCA_CODE, FUTURES_GRID: FUTURES_GRID_CODE}
SLIPPAGE_DEFAULT = Decimal("2")
ZERO = Decimal(0)
HUNDRED = Decimal(100)


FUNDING_TIMEFRAME = "1h"
FUNDING_WINDOW_MS = 3 * DAY_MS  # the 3-day rate that sets the direction


def funding_settings(values: Mapping[str, object]) -> FundingArbSettings:
    """The simulator settings from validated parameters; the spreads are percent in the form and
    fractions in the simulator."""
    return FundingArbSettings(
        buffer_pct=Decimal(str(values["buffer_pct"])),
        leverage=int(str(values["leverage"])),
        entry_spread=Decimal(str(values["entry_spread"])) / HUNDRED,
        exit_spread=Decimal(str(values["exit_spread"])) / HUNDRED,
    )


def _unavailable_hint(bot: str) -> str:
    if bot == FUNDING_ARB:
        return "the funding arbitrage live driver is not built yet; backtest it through the service"
    return "rebalancing runs as an agent session: use rebalance_preview, backtest and start"


def _unavailable(bot: str) -> DomainError:
    return DomainError(
        ErrorInfo(
            code="bot_not_available",
            message=f"The {bot} bot has no sandbox strategy.",
            hint=_unavailable_hint(bot),
            location="bot",
        )
    )


def rebalance_setup(raw: Mapping[str, object]) -> Setup:
    return setup_from_params(validate_bot_params(REBALANCE, raw))


def bot_code(bot: str) -> str:
    if bot not in CODE_BY_BOT:
        raise _unavailable(bot)
    return CODE_BY_BOT[bot]


@dataclass(frozen=True, slots=True)
class BotSummary:
    bot: str
    reserved_name: str
    parameters: list[dict[str, object]] = field(default_factory=list[dict[str, object]])


def describe_bots() -> list[BotSummary]:
    out: list[BotSummary] = []
    for bot in BOT_TYPES:
        rows: list[dict[str, object]] = []
        for spec in specs_for(bot):
            rows.append(
                {
                    "name": spec.name,
                    "label": spec.label,
                    "kind": spec.kind,
                    "required": spec.required,
                    "default": _plain(spec.default),
                    "minimum": None if spec.minimum is None else str(spec.minimum),
                    "maximum": None if spec.maximum is None else str(spec.maximum),
                    "choices": list(spec.choices),
                    "unit": spec.unit,
                    "hint": spec.hint,
                }
            )
        out.append(BotSummary(bot, f"bot.{bot}", rows))
    return out


def numbers_dict(numbers: GridNumbers | DcaNumbers | FuturesGridNumbers) -> dict[str, Any]:
    if isinstance(numbers, FuturesGridNumbers):
        return {
            "grid_profit": fmt_decimal(numbers.grid_profit),
            "floating_pnl": fmt_decimal(numbers.floating_pnl),
            "total_pnl": fmt_decimal(numbers.total_pnl),
            "apr": fmt_decimal(numbers.apr),
            "runtime_ms": numbers.runtime_ms,
            "matched_trades": numbers.matched_trades,
            "position": fmt_decimal(numbers.position),
            "liquidation_price": None
            if numbers.liquidation_price is None
            else fmt_decimal(numbers.liquidation_price),
        }
    if isinstance(numbers, GridNumbers):
        return {
            "grid_profit": fmt_decimal(numbers.grid_profit),
            "floating_pnl": fmt_decimal(numbers.floating_pnl),
            "total_pnl": fmt_decimal(numbers.total_pnl),
            "apr": fmt_decimal(numbers.apr),
            "runtime_ms": numbers.runtime_ms,
            "matched_trades": numbers.matched_trades,
            "base_held": fmt_decimal(numbers.base_held),
        }
    return {
        "rounds_completed": numbers.rounds_completed,
        "average_entry": None
        if numbers.average_entry is None
        else fmt_decimal(numbers.average_entry),
        "dca_filled": numbers.dca_filled,
        "base_held": fmt_decimal(numbers.base_held),
        "total_pnl": fmt_decimal(numbers.total_pnl),
    }


def _plain(value: object) -> object:
    return str(value) if isinstance(value, Decimal) else value


class BotService:
    def __init__(
        self,
        strategies: StrategyService,
        backtests: RunBacktest,
        live: LiveControl | None,
        market: MarketDataService,
        agents: AgentService | None = None,
        tickers: TickerService | None = None,
        funding: FundingArbLive | None = None,
    ) -> None:
        self._funding = funding
        self._strategies = strategies
        self._backtests = backtests
        self._live = live
        self._market = market
        self._agents = agents
        self._tickers = tickers

    async def base_asset(self, symbol: str) -> str:
        return (await self._market.symbol_info(symbol)).base_asset

    async def dust(self, symbol: str) -> Decimal:
        """The smallest base quantity a symbol trades in: a smaller remainder counts as flat."""
        return (await self._market.symbol_info(symbol)).lot_size.step_size

    async def preview(
        self,
        bot: str,
        raw: Mapping[str, object],
        symbol: str,
        reference_price: Decimal | None = None,
    ) -> dict[str, Any]:
        if bot == REBALANCE:
            raise _rebalance_only("preview")
        values = validate_bot_params(bot, raw)
        if bot == FUNDING_ARB:
            return await self._funding_preview(values, reference_price)
        info = await self._market.symbol_info(symbol)
        tick = info.price_filter.tick_size
        step = info.lot_size.step_size
        lower = Decimal(str(values.get("lower_price", 0)))
        upper = Decimal(str(values.get("upper_price", 0)))
        if bot == GRID:
            reference = reference_price or (lower + upper) / 2
            preview = grid_preview(dict(raw), reference, step, tick)
            return {
                "bot": bot,
                "symbol": symbol,
                "reference_price": str(reference),
                "levels": [str(level) for level in preview.levels],
                "quote_per_grid": str(preview.quote_per_grid),
                "profit_per_grid_gross": str(preview.profit_per_grid_gross),
                "profit_per_grid_net": str(preview.profit_per_grid_net),
                "funds_needed": str(preview.funds_needed),
                "base_to_buy": str(preview.base_to_buy),
                "warnings": _grid_warnings(reference, lower, upper),
            }
        if bot == FUTURES_GRID:
            reference = reference_price or (lower + upper) / 2
            fpreview = futures_grid_preview(dict(raw), reference, step, tick)
            return {
                "bot": bot,
                "symbol": symbol,
                "reference_price": str(reference),
                "levels": [fmt_decimal(level) for level in fpreview.levels],
                "leverage": fpreview.leverage,
                "notional_per_level": fmt_decimal(fpreview.notional_per_level),
                "margin_per_level": fmt_decimal(fpreview.margin_per_level),
                "profit_per_grid_gross": fmt_decimal(fpreview.profit_per_grid_gross),
                "profit_per_grid_net": fmt_decimal(fpreview.profit_per_grid_net),
                "initial_position": fmt_decimal(fpreview.initial_position),
                "initial_margin": fmt_decimal(fpreview.initial_margin),
                "warnings": _grid_warnings(reference, lower, upper),
            }
        if bot == DCA:
            base = _dca_reference(values, reference_price)
            levels = dca_levels(
                base,
                Decimal(str(values["price_deviation"])),
                Decimal(str(values["deviation_multiplier"])),
                Decimal(str(values["dca_order"])),
                Decimal(str(values["dca_size_multiplier"])),
                int(str(values["max_dca_orders"])),
                Decimal(str(values["lower_price"])) if "lower_price" in values else None,
                Decimal(str(values["upper_price"])) if "upper_price" in values else None,
            )
            return {
                "bot": bot,
                "symbol": symbol,
                "reference_price": str(base),
                "dca_levels": [
                    {
                        "index": level.index,
                        "trigger": str(level.trigger),
                        "size": str(level.size),
                        "cumulative_pct": str(level.cumulative_pct),
                    }
                    for level in levels
                ],
                "base_order": str(values["base_order"]),
                "round_quote_max": str(
                    Decimal(str(values["base_order"]))
                    + sum((level.size for level in levels), Decimal(0))
                ),
            }
        raise _unavailable(bot)

    async def rebalance_preview(
        self, raw: Mapping[str, object], prices: Mapping[str, Decimal] | None
    ) -> dict[str, Any]:
        """The orders of the initial allocation at the given prices (keyed by symbol). Without
        prices, the current last prices of the coins come from the market-data port."""
        setup = rebalance_setup(raw)
        if prices is None and self._tickers is not None:
            tickers = await self._tickers.tickers(list(setup.symbols), TICKER_TTL_MS)
            prices = {s: ticker.last for s, ticker in tickers.items()}
        if prices is None or any(s not in prices for s in setup.symbols):
            raise DomainError(
                ErrorInfo(
                    code="invalid_request",
                    message="The rebalance preview needs a reference price for every coin.",
                    hint="pass prices, keyed by symbol, for example BTCUSDT: 20000",
                    location="prices",
                )
            )
        infos = {s: await self._market.symbol_info(s) for s in setup.symbols}
        plan = plan_rebalance(
            setup.targets,
            {s: Decimal(0) for s in setup.symbols},
            {s: prices[s] for s in setup.symbols},
            infos,
            setup.investment,
            setup.threshold,
            FeeSchedule().taker,
            force=True,
        )
        return {
            "bot": REBALANCE,
            "quote": setup.quote,
            "investment": fmt_decimal(setup.investment),
            "targets": {s: fmt_decimal(p) for s, p in setup.targets.items()},
            "trigger": setup.trigger,
            "interval": setup.interval,
            "timeframe": setup.timeframe,
            "every": setup.every,
            "orders": [
                {
                    "symbol": o.symbol,
                    "side": o.side.value,
                    "quantity": fmt_decimal(o.quantity),
                    "price": fmt_decimal(o.price),
                }
                for o in plan.orders
            ],
            "warnings": [],
        }

    async def rebalance_backtest(
        self, raw: Mapping[str, object], start: int, end: int
    ) -> tuple[RunRecord, SimResult | None]:
        """Simulate the rebalance over the candles of every coin at the session timeframe. It is a
        run like a backtest (F12): saved and listed, counted as an attempt, and the same status and
        errors. The result is None when the run failed; the record says why."""
        setup = rebalance_setup(raw)
        req = BacktestRequest(
            code=json.dumps(setup_to_json(setup), sort_keys=True),
            symbol=setup.symbols[0],
            timeframe=setup.timeframe,
            start=start,
            end=end,
            initial_quote=setup.investment,
            strategy=f"bot.{REBALANCE}",
        )
        record = await self._backtests.start_multi(req, setup.symbols)
        outcome: list[SimResult] = []

        async def body(run: RunRecord) -> None:
            outcome.append(await self._simulate(setup, run))

        record = await self._backtests.run_with(record, body)
        return record, outcome[0] if outcome else None

    async def _simulate(self, setup: Setup, run: RunRecord) -> SimResult:
        """Fill the run from the rebalance simulator: fills, equity, metrics (F06 rules)."""
        req = run.request
        infos = {s: await self._market.symbol_info(s) for s in setup.symbols}
        for symbol in setup.symbols:
            report = await self._market.download(symbol, setup.timeframe, req.start, req.end)
            run.notices.extend(Notice("download_warning", text) for text in report.warnings)
        series = {
            s: self._market.load(s, setup.timeframe, req.start, req.end).candles
            for s in setup.symbols
        }
        rows = align(series)
        if not rows:
            raise DomainError(
                ErrorInfo(
                    code="no_data",
                    message="No candles are stored for every coin in this period.",
                    hint="call download_data for each coin first, or check the dates",
                    location="start",
                )
            )
        settings = SimSettings(
            targets=setup.targets,
            threshold=setup.threshold,
            every=setup.every,
            investment=setup.investment,
            quote=setup.quote,
            fees=FeeSchedule(),
        )
        result = simulate(series, infos, settings)
        run.bars = len(result.equity_curve)
        run.quote_asset = setup.quote
        run.equity_curve = result.equity_curve
        run.fills = result.fills
        # The benchmark is the buy and hold of the whole initial allocation (hold_curve), not of
        # the first coin: the alpha and beta and the buy-and-hold return are against it.
        hold = [
            Candle(
                t=p.time,
                o=float(p.equity),
                h=float(p.equity),
                l=float(p.equity),
                c=float(p.equity),
                v=0.0,
            )
            for p in result.hold_curve
        ]
        metrics = compute_metrics(
            MetricsInput(
                equity=[(p.time, float(p.equity)) for p in result.equity_curve],
                candles=hold,
                fills=result.fills,
                initial_equity=float(setup.investment),
                periods_per_year=DAYS_PER_YEAR * DAY_MS / TIMEFRAME_MS[setup.timeframe],
                quote_asset=setup.quote,
            )
        )
        held = pct_change(float(setup.investment), float(result.hold_value))
        run.metrics = replace(metrics, buy_and_hold_return_pct=held)
        return result

    async def rebalance_start(self, raw: Mapping[str, object], by: str = PERSON) -> AgentView:
        """Start the rebalance as an agent session with the deterministic driver."""
        if self._agents is None:
            for symbol in rebalance_setup(raw).targets:
                if self._market.exchange_of(symbol) == VENUE_YAHOO:
                    raise live_refusal(symbol)
            raise DomainError(
                ErrorInfo(
                    code="live_unavailable",
                    message="Live runs are not available here.",
                    hint="start the server with live trading enabled",
                )
            )
        setup = rebalance_setup(raw)
        return await self._agents.start(
            AgentStartRequest(
                symbols=list(setup.symbols),
                quote=setup.investment,
                by=by,
                driver=DRIVER_REBALANCE,
                rebalance=dict(raw),
            )
        )

    async def rebalance_session(self, agent_id: str) -> AgentView | None:
        """The view of a bot.rebalance session with this id; None when there is no such session."""
        if self._agents is None:
            return None
        try:
            view = await self._agents.view(agent_id)
        except DomainError as exc:
            if exc.info.code == "agent_not_found":
                return None
            raise
        return view if view.record.config.driver == DRIVER_REBALANCE else None

    async def rebalance_numbers(self, view: AgentView) -> dict[str, Any]:
        """The bot numbers of a rebalance session, from its settings, journal and last prices."""
        raw = view.record.config.rebalance
        if self._agents is None or raw is None:
            raise DomainError(ErrorInfo(code="not_rebalance", message="not a rebalance session"))
        config = view.record.config
        setup = setup_from_json(raw)
        infos, fees = self._agents.symbol_rules()
        journal = await self._agents.journal(config.agent_id)
        held = self._held(view, setup, infos, fees, raw)
        return rebalance_live_numbers(view, setup, held, rebalances_done(journal))

    def _held(
        self,
        view: AgentView,
        setup: Setup,
        infos: Mapping[str, SymbolInfo],
        fees: Mapping[str, FeeSchedule],
        raw: Mapping[str, Any],
    ) -> Decimal | None:
        start_raw = raw.get("start_prices")
        if not isinstance(start_raw, Mapping):
            return None  # a session started before the benchmark prices were stored
        start = {s: Decimal(str(p)) for s, p in start_raw.items()}  # pyright: ignore[reportUnknownArgumentType]
        now = _now_prices(view)
        if any(s not in start or s not in now for s in setup.symbols):
            return None
        return held_value(setup, infos, fees, start, now, view.record.config.created)

    async def _funding_preview(
        self, values: Mapping[str, object], reference_price: Decimal | None
    ) -> dict[str, Any]:
        """The funding arbitrage's sizing at a reference price, with the 3-day rate and direction
        of the symbol now (the same numbers the start shows)."""
        symbol = str(values["symbol"])
        info = await self._market.symbol_info(symbol)
        if reference_price is None:
            raise DomainError(
                ErrorInfo(
                    code="reference_price_needed",
                    message="A funding arbitrage preview needs a reference price.",
                    hint="give reference_price, the spot price to size the position at",
                    location="reference_price",
                )
            )
        settings = funding_settings(values)
        sizing = size_position(
            POSITIVE_CARRY,
            Decimal(str(values["investment"])),
            reference_price,
            info.lot_size.step_size,
            settings.buffer_pct,
        )
        rate = await self._funding_service().rate_3d(symbol)
        direction = direction_of(rate)
        return {
            "bot": FUNDING_ARB,
            "symbol": symbol,
            "reference_price": str(reference_price),
            "rate_3d": str(rate),
            "direction": direction,
            "apr": str(apr(rate)),
            "investment": str(sizing.investment),
            "buffer": str(sizing.buffer),
            "deployed": str(sizing.deployed),
            "quantity": str(sizing.quantity),
            "notional": str(sizing.notional),
            "leverage": settings.leverage,
            "entry_spread": str(settings.entry_spread),
            "exit_spread": str(settings.exit_spread),
        }

    def _funding_service(self) -> FundingArbLive:
        if self._funding is None:
            raise DomainError(
                ErrorInfo(
                    code="live_unavailable",
                    message="Live funding arbitrage bots are not available here.",
                    hint="start the server with live trading enabled",
                )
            )
        return self._funding

    async def funding_start(self, raw: Mapping[str, object]) -> dict[str, Any]:
        """Start a funding arbitrage bot: both legs open at the entry spread, or wait for it."""
        values = validate_bot_params(FUNDING_ARB, raw)
        return await self._funding_service().start_bot(
            str(values["symbol"]),
            Decimal(str(values["investment"])),
            int(str(values["leverage"])),
            funding_settings(values),
        )

    async def funding_status(self, bot_id: str) -> dict[str, Any] | None:
        if self._funding is None:
            return None
        return await self._funding.status(bot_id)

    async def funding_stop(self, bot_id: str, close: bool = True) -> dict[str, Any]:
        return await self._funding_service().stop(bot_id, close)

    async def funding_backtest(
        self, raw: Mapping[str, object], start: int, end: int
    ) -> dict[str, Any]:
        """The backtest of a funding arbitrage bot as a plain result (no run is saved)."""
        result = await self.funding_arb_backtest(raw, start, end)
        return funding_result_dict(result)

    async def funding_arb_backtest(
        self, raw: Mapping[str, object], start: int, end: int
    ) -> FundingResult:
        """Simulate the funding arbitrage on the stored spot candles, the futures mark candles and
        the funding rates of the period (F25). The 3-day rate before `start` sets the direction;
        the position is still open at `end` unless it was liquidated."""
        values = validate_bot_params(FUNDING_ARB, raw)
        symbol = str(values["symbol"])
        timeframe = FUNDING_TIMEFRAME
        info = await self._market.symbol_info(symbol)
        await self._market.download(symbol, timeframe, start, end)
        spot = self._market.load(symbol, timeframe, start, end).candles
        await self._market.download_mark(symbol, timeframe, start, end)
        marks = {c.t: c for c in self._market.load_mark(symbol, timeframe, start, end).candles}
        window = start - FUNDING_WINDOW_MS
        await self._market.download_funding(symbol, window, end)
        funding, _ = self._market.load_funding(symbol, window, end)
        steps = build_steps(spot, marks, funding, TIMEFRAME_MS[timeframe])
        if not steps:
            raise DomainError(
                ErrorInfo(
                    code="no_data",
                    message="No spot and mark candles are stored together for this period.",
                    hint="check the dates, or download the spot and futures data first",
                    location="start",
                )
            )
        return simulate_hedge(
            steps,
            history_rates(funding, start),
            Decimal(str(values["investment"])),
            funding_settings(values),
            lot_step=info.lot_size.step_size,
            step_ms=TIMEFRAME_MS[timeframe],
        )

    async def ensure_version(self, bot: str) -> SaveResult:
        """Write the bot's built-in code as its reserved version, if it changed (app only)."""
        return await self._strategies.save(f"bot.{bot}", bot_code(bot), system=True)

    def strategy_params_for(self, bot: str, raw: Mapping[str, object]) -> dict[str, object]:
        return strategy_params(bot, validate_bot_params(bot, raw))

    async def backtest(
        self,
        bot: str,
        raw: Mapping[str, object],
        symbol: str,
        timeframe: str,
        start: int,
        end: int,
        initial_quote: Decimal,
        slippage_bps: Decimal = SLIPPAGE_DEFAULT,
        bar_magnifier: bool = False,
    ) -> RunRecord:
        values = validate_bot_params(bot, raw)
        params = strategy_params(bot, values)
        version = await self.ensure_version(bot)
        if bot == FUTURES_GRID:
            # F26: the futures grid is margined by its investment, on the futures engine
            initial_quote = Decimal(str(values["investment"]))
        req = BacktestRequest(
            code=bot_code(bot),
            symbol=symbol,
            timeframe=timeframe,
            start=start,
            end=end,
            params=params,
            initial_quote=initial_quote,
            slippage_bps=slippage_bps,
            bar_magnifier=bar_magnifier,
            strategy=f"bot.{bot}",
            strategy_version=version.version,
            **_futures_request(bot, values),
        )
        return await self._backtests.execute(req)

    async def start(
        self,
        bot: str,
        raw: Mapping[str, object],
        symbol: str,
        timeframe: str,
        quote: Decimal,
        stops: RiskStops | None = None,
    ) -> RunView:
        if self._live is None:
            raise DomainError(
                ErrorInfo(
                    code="live_unavailable",
                    message="Live runs are not available here.",
                    hint="start the server with live trading enabled",
                )
            )
        values = validate_bot_params(bot, raw)
        params = strategy_params(bot, values)
        await self.ensure_version(bot)
        if bot == FUTURES_GRID:
            quote = Decimal(str(values["investment"]))  # F26: reserved as the initial margin
        return await self._live.start(
            StartRequest(
                symbol=symbol,
                timeframe=timeframe,
                quote=quote,
                strategy=f"bot.{bot}",
                params=dict(params),
                stops=stops or RiskStops(),
                label=f"bot.{bot}",
                **_futures_start(bot, values),
            )
        )

    async def live_numbers_of(
        self, bot: str, view: RunView
    ) -> GridNumbers | DcaNumbers | FuturesGridNumbers:
        """The bot numbers of a live run; a futures grid also shows its liquidation price."""
        config = view.record.config
        liquidation = None
        if bot == FUTURES_GRID and self._live is not None:
            liquidation = await self._live.liquidation_price(config.run_id)
        return live_numbers(
            bot,
            view,
            config.base_asset,
            await self.dust(config.symbol),
            liquidation=liquidation,
        )


def funding_result_dict(result: FundingResult) -> dict[str, Any]:
    """The simulated funding arbitrage: its end state and the bot numbers (strings)."""
    numbers = result.numbers
    return {
        "state": result.state,
        "periods": result.periods,
        "equity": str(result.equity),
        "liquidation_price": str(result.liquidation_price),
        "bot_numbers": {}
        if numbers is None
        else {
            "funding_collected": str(numbers.funding_collected),
            "basis_pnl": str(numbers.basis_pnl),
            "fees": str(numbers.fees),
            "net": str(numbers.net),
            "apr": str(numbers.apr),
            "runtime_ms": numbers.runtime_ms,
        },
    }


def _futures_request(bot: str, values: Mapping[str, object]) -> dict[str, Any]:
    """The futures fields of a backtest request: a futures grid runs on the futures engine, at its
    leverage, and ends at a liquidation. Other bots run on spot as before."""
    if bot != FUTURES_GRID:
        return {}
    return {
        "market": "futures",
        "leverage": int(str(values["leverage"])),
        "stop_on_liquidation": True,
    }


def _futures_start(bot: str, values: Mapping[str, object]) -> dict[str, Any]:
    if bot != FUTURES_GRID:
        return {}
    return {
        "market": "futures",
        "leverage": int(str(values["leverage"])),
        "stop_on_liquidation": True,
    }


def _rebalance_only(action: str) -> DomainError:
    return DomainError(
        ErrorInfo(
            code="bot_not_available",
            message=f"The rebalance bot has no {action} through the strategy path.",
            hint="use rebalance_preview, rebalance_backtest or rebalance_start",
            location="bot",
        )
    )


def _dca_reference(values: Mapping[str, object], reference_price: Decimal | None) -> Decimal:
    """The price the base order fills at: the one given, else the middle of the range."""
    if reference_price is not None:
        return reference_price
    if "lower_price" in values and "upper_price" in values:
        low = Decimal(str(values["lower_price"]))
        high = Decimal(str(values["upper_price"]))
        return (low + high) / 2
    raise DomainError(
        ErrorInfo(
            code="invalid_request",
            message="The DCA preview needs a reference price.",
            hint="pass reference_price: the price the base order would fill at",
            location="reference_price",
        )
    )


def _grid_warnings(reference: Decimal, lower: Decimal, upper: Decimal) -> list[str]:
    if lower <= reference <= upper:
        return []
    return ["the price is outside the range: nothing is placed until it returns"]


def run_numbers(
    bot: str,
    record: RunRecord,
    base: str,
    dust: Decimal,
) -> GridNumbers | DcaNumbers | FuturesGridNumbers:
    """The bot numbers of a backtest run."""
    curve = record.equity_curve
    final = curve[-1].equity if curve else Decimal(0)
    initial = record.request.initial_quote
    if bot == FUTURES_GRID:
        started = curve[0].time if curve else record.request.start
        ended = curve[-1].time if curve else record.request.end
        return futures_grid_numbers(
            record.fills,
            final_equity=final,
            initial=initial,
            started=started,
            ended=ended,
            liquidation_price=_backtest_liquidation(record),
        )
    if bot == GRID:
        started = curve[0].time if curve else record.request.start
        ended = curve[-1].time if curve else record.request.end
        return grid_numbers(
            record.fills, base, final_equity=final, initial=initial, started=started, ended=ended
        )
    return dca_numbers(record.fills, base, final_equity=final, initial=initial, dust=dust)


def _backtest_liquidation(record: RunRecord) -> Decimal | None:
    """The liquidation price of the open leg a futures run ended with, if any."""
    for position in (record.futures or {}).get("positions", []):
        price = position.get("liquidation_price")
        if price is not None:
            return Decimal(str(price))
    return None


def live_numbers(
    bot: str,
    view: RunView,
    base: str,
    dust: Decimal,
    liquidation: Decimal | None = None,
) -> GridNumbers | DcaNumbers | FuturesGridNumbers:
    """The bot numbers of a live run, from its fills and its equity curve."""
    record = view.record
    final = view.current_value or Decimal(0)
    initial = record.config.start_value
    if bot == FUTURES_GRID:
        ended = view.equity[-1].time if view.equity else record.config.created
        return futures_grid_numbers(
            view.fills,
            final_equity=final,
            initial=initial,
            started=record.config.created,
            ended=ended,
            liquidation_price=liquidation,
        )
    if bot == GRID:
        ended = view.equity[-1].time if view.equity else record.config.created
        return grid_numbers(
            view.fills,
            base,
            final_equity=final,
            initial=initial,
            started=record.config.created,
            ended=ended,
        )
    return dca_numbers(view.fills, base, final_equity=final, initial=initial, dust=dust)


def rebalance_numbers(result: SimResult) -> dict[str, Any]:
    """The rebalance numbers of a backtest: P&L against buying and holding the first allocation."""
    return {
        "final_value": fmt_decimal(result.final_value),
        "hold_value": fmt_decimal(result.hold_value),
        "pnl": fmt_decimal(result.pnl),
        "pnl_vs_hold": fmt_decimal(result.pnl_vs_hold),
        "rebalances": result.rebalances,
        "trades": len(result.fills),
        "decisions": len(result.decisions),
    }


def rebalance_live_numbers(
    view: AgentView, setup: Setup, held: Decimal | None, rebalances: int
) -> dict[str, Any]:
    """The rebalance numbers of a live session: equity and P&L against the budget, each coin's
    target and current share of the equity (percent), the rebalances done, and P&L against buying
    and holding the initial allocation. The benchmark is None when the start prices are unknown."""
    config = view.record.config
    equity = view.equity if view.equity is not None else config.start_value
    coins = {s: s.removesuffix(setup.quote) for s in setup.symbols}
    values = {p.symbol: p.value or ZERO for p in view.positions}
    shares = (
        None
        if view.equity is None or view.equity <= 0
        else {coins[s]: fmt_decimal(values.get(s, ZERO) / equity * HUNDRED) for s in setup.symbols}
    )
    return {
        "equity": fmt_decimal(equity),
        "pnl": fmt_decimal(equity - config.start_value),
        "targets": {coins[s]: fmt_decimal(p) for s, p in setup.targets.items()},
        "current": shares,
        "rebalances": rebalances,
        "hold_value": None if held is None else fmt_decimal(held),
        "pnl_vs_hold": None
        if held is None or view.equity is None
        else fmt_decimal(view.equity - held),
    }


def rebalances_done(journal: Sequence[DecisionRecord]) -> int:
    """The decisions that placed orders, less the initial allocation (the first of them)."""
    placed = sum(1 for decision in journal if decision.orders_placed)
    return max(0, placed - 1)


def _now_prices(view: AgentView) -> dict[str, Decimal]:
    """The last price of each coin the session knows, the same prices as its equity."""
    prices = dict(view.record.state.prices)
    for position in view.positions:
        if position.last is not None:
            prices[position.symbol] = position.last
    return prices


def bot_of(strategy: str | None) -> str | None:
    """The bot type of a strategy reference such as "bot.grid@2", or None."""
    if strategy is None:
        return None
    name = strategy.partition("@")[0]
    if not name.startswith("bot."):
        return None
    kind = name[len("bot.") :]
    return kind if kind in BOT_TYPES else None


__all__ = [
    "BotService",
    "bot_code",
    "bot_of",
    "describe_bots",
    "live_numbers",
    "rebalance_live_numbers",
    "rebalance_numbers",
    "rebalances_done",
    "run_numbers",
]
