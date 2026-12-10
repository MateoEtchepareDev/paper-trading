"""Preset bots (F21): list, preview, backtest and start, the same as the MCP tools (any user)."""

from decimal import Decimal
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from papertrading.adapters.inbound.rest.context import ApiContext, ApiDep
from papertrading.adapters.inbound.rest.paper import parse_decimal
from papertrading.adapters.inbound.rest.schemas import Body
from papertrading.application.bots import (
    BotService,
    bot_of,
    describe_bots,
    numbers_dict,
    rebalance_numbers,
    rebalance_setup,
    run_numbers,
)
from papertrading.application.runs import finite_decimal
from papertrading.application.times import parse_time
from papertrading.bots.params import FUNDING_ARB, REBALANCE
from papertrading.domain.errors import DomainError, ErrorInfo, fmt_decimal
from papertrading.domain.live.risk import RiskStops

router = APIRouter()


class PreviewIn(Body):
    bot: str
    params: dict[str, Any] = Field(default_factory=dict)
    symbol: str = ""
    reference_price: str | None = None
    prices: dict[str, str] | None = None  # rebalance: the price of each coin, by symbol


class BacktestIn(Body):
    bot: str
    params: dict[str, Any] = Field(default_factory=dict)
    symbol: str = ""  # unused by rebalance, which takes its coins and timeframe from params
    timeframe: str = ""
    start: str | int
    end: str | int
    initial_quote: str = "10000"
    bar_magnifier: bool = False


class StartIn(Body):
    bot: str
    params: dict[str, Any] = Field(default_factory=dict)
    symbol: str = ""  # unused by rebalance
    timeframe: str = ""
    quote: str = "0"
    stop_loss_pct: str | None = None
    take_profit_pct: str | None = None
    stop_below: str | None = None
    stop_above: str | None = None


class BotTypeOut(BaseModel):
    bot: str
    reserved_name: str
    parameters: list[dict[str, Any]]


class BotsOut(BaseModel):
    bots: list[BotTypeOut]


class BacktestOut(BaseModel):
    run_id: str
    status: str
    symbol: str
    timeframe: str
    bars: int
    warnings: list[str]
    bot_numbers: dict[str, Any]


class StartOut(BaseModel):
    run_id: str
    symbol: str
    label: str
    start_quote: str
    quote_asset: str
    bot_numbers: dict[str, Any]


def _service(api: ApiContext) -> BotService:
    if api.bots is None:
        raise DomainError(
            ErrorInfo(code="bots_unavailable", message="The bots are not configured.")
        )
    return api.bots


def _stops(body: StartIn) -> RiskStops:
    return RiskStops(
        stop_loss_pct=parse_decimal("stop_loss_pct", body.stop_loss_pct),
        take_profit_pct=parse_decimal("take_profit_pct", body.take_profit_pct),
        stop_below=parse_decimal("stop_below", body.stop_below),
        stop_above=parse_decimal("stop_above", body.stop_above),
    )


@router.get("/bots", response_model=BotsOut, summary="The preset bots and their parameters")
def list_bots() -> BotsOut:
    return BotsOut(
        bots=[
            BotTypeOut(bot=item.bot, reserved_name=item.reserved_name, parameters=item.parameters)
            for item in describe_bots()
        ]
    )


@router.post("/bots/preview", summary="Check settings and show levels, funds and warnings")
async def preview(api: ApiDep, body: PreviewIn) -> dict[str, Any]:
    if body.bot == REBALANCE:
        prices = None
        if body.prices is not None:
            prices = {s.upper(): Decimal(v) for s, v in body.prices.items()}
        return await _service(api).rebalance_preview(body.params, prices)
    reference = parse_decimal("reference_price", body.reference_price)
    return await _service(api).preview(body.bot, body.params, body.symbol.upper(), reference)


@router.post(
    "/bots/backtest",
    response_model=BacktestOut | dict[str, Any],
    summary="Backtest a bot (an attempt); a funding arbitrage bot returns its simulated numbers",
)
async def backtest(api: ApiDep, body: BacktestIn) -> Any:
    service = _service(api)
    if body.bot == FUNDING_ARB:
        return await service.funding_backtest(
            body.params, parse_time(body.start, "start"), parse_time(body.end, "end")
        )
    if body.bot == REBALANCE:
        record, result = await service.rebalance_backtest(
            body.params, parse_time(body.start, "start"), parse_time(body.end, "end")
        )
        return BacktestOut(
            run_id=record.run_id,
            status=str(record.status),
            symbol=",".join(rebalance_setup(body.params).symbols),
            timeframe=record.request.timeframe,
            bars=record.bars,
            warnings=list(record.warnings),
            bot_numbers={} if result is None else rebalance_numbers(result),
        )
    symbol = body.symbol.upper()
    record = await service.backtest(
        body.bot,
        body.params,
        symbol,
        body.timeframe,
        parse_time(body.start, "start"),
        parse_time(body.end, "end"),
        finite_decimal("initial_quote", body.initial_quote),
        bar_magnifier=body.bar_magnifier,
    )
    numbers = run_numbers(
        body.bot,
        record,
        await service.base_asset(symbol),
        await service.dust(symbol),
    )
    return BacktestOut(
        run_id=record.run_id,
        status=str(record.status),
        symbol=symbol,
        timeframe=body.timeframe,
        bars=record.bars,
        warnings=list(record.warnings),
        bot_numbers=numbers_dict(numbers),
    )


@router.post(
    "/bots/start",
    response_model=StartOut | dict[str, Any],
    summary="Start a bot on live prices; a funding arbitrage bot returns its bot_id and state",
)
async def start(api: ApiDep, body: StartIn) -> Any:
    service = _service(api)
    if body.bot == FUNDING_ARB:
        return await service.funding_start(body.params)
    if body.bot == REBALANCE:
        view = await service.rebalance_start(body.params)
        config = view.record.config
        return StartOut(
            run_id=config.agent_id,
            symbol=",".join(config.symbols),
            label=f"bot.{REBALANCE}",
            start_quote=fmt_decimal(config.start_value),
            quote_asset=config.quote_asset,
            bot_numbers=await service.rebalance_numbers(view),
        )
    symbol = body.symbol.upper()
    view = await service.start(
        body.bot,
        body.params,
        symbol,
        body.timeframe,
        Decimal(body.quote),
        _stops(body),
    )
    config = view.record.config
    numbers = await service.live_numbers_of(body.bot, view)
    return StartOut(
        run_id=config.run_id,
        symbol=config.symbol,
        label=config.label,
        start_quote=fmt_decimal(config.start_quote),
        quote_asset=config.quote_asset,
        bot_numbers=numbers_dict(numbers),
    )


@router.get(
    "/bots/live/{run_id}",
    summary="The bot numbers of a live bot run or rebalancing session",
)
async def live_bot_numbers(api: ApiDep, run_id: str) -> dict[str, Any]:
    funding = await _service(api).funding_status(run_id)
    if funding is not None:
        return {
            "run_id": run_id,
            "bot": FUNDING_ARB,
            "bot_numbers": funding["bot_numbers"],
            "state": funding,
        }
    session = await _service(api).rebalance_session(run_id)
    if session is not None:
        numbers = await _service(api).rebalance_numbers(session)
        return {"run_id": run_id, "bot": REBALANCE, "bot_numbers": numbers}
    if api.services.live is None:
        raise DomainError(ErrorInfo(code="live_unavailable", message="Live runs are off."))
    view = await api.services.live.view(run_id)
    kind = bot_of(view.record.config.label)
    if kind is None:
        raise DomainError(
            ErrorInfo(
                code="not_a_bot",
                message=f"Run {run_id} is not a preset bot run.",
                hint="bot numbers exist for runs started with start_bot",
                location="run_id",
            )
        )
    numbers = await _service(api).live_numbers_of(kind, view)
    return {"run_id": run_id, "bot": kind, "bot_numbers": numbers_dict(numbers)}


@router.post(
    "/bots/funding/{bot_id}/stop",
    summary="End a funding arbitrage bot; close=false keeps both legs open",
)
async def stop_funding(api: ApiDep, bot_id: str, close: bool = True) -> dict[str, Any]:
    return await _service(api).funding_stop(bot_id, close)
