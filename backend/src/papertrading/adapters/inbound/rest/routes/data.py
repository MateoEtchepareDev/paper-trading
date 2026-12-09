"""U2: stored candle datasets and downloads from the exchange."""

from dataclasses import asdict

from fastapi import APIRouter

from papertrading.adapters.inbound.rest.context import ApiDep
from papertrading.adapters.inbound.rest.schemas import (
    AddSymbolIn,
    DatasetOut,
    DownloadIn,
    DownloadOut,
    StoredCandleOut,
    StoredCandlesOut,
    SymbolOut,
)
from papertrading.application.candle_view import resample, serve_timeframe
from papertrading.application.ports import TIMEFRAME_MS
from papertrading.application.runs import invalid_request
from papertrading.application.times import parse_time
from papertrading.domain.errors import DomainError, ErrorInfo, shape_error
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.market.calendar import ASSET_CLASSES

router = APIRouter()


@router.get("/data", response_model=list[DatasetOut], summary="Stored candle datasets")
def list_data(api: ApiDep) -> list[DatasetOut]:
    return [DatasetOut(**asdict(dataset)) for dataset in api.services.market.list()]


@router.post(
    "/data/download",
    response_model=DownloadOut,
    summary="Download and store candles for a symbol, timeframe and period",
)
async def download_data(api: ApiDep, body: DownloadIn) -> DownloadOut:
    report = await api.services.market.download(
        body.symbol,
        body.timeframe,
        parse_time(body.start, "start"),
        parse_time(body.end, "end"),
    )
    return DownloadOut(
        symbol=body.symbol,
        timeframe=body.timeframe,
        start=report.start,
        end=report.end,
        downloaded=report.downloaded,
        already_stored=report.already_stored,
        gaps=[list(gap) for gap in report.gaps],
        warnings=report.warnings,
    )


@router.get(
    "/data/candles",
    response_model=StoredCandlesOut,
    summary="Stored candles for a chart; resampled above 20,000; holdout data never returned",
)
async def stored_candles(
    api: ApiDep,
    symbol: str,
    timeframe: str,
    start: str,
    end: str,
    exchange: str | None = None,
) -> StoredCandlesOut:
    if timeframe not in TIMEFRAME_MS:
        raise shape_error("timeframe", f"timeframe must be one of {', '.join(TIMEFRAME_MS)}")
    market = api.services.market
    first = parse_time(start, "start")
    last = parse_time(end, "end")
    if last <= first:
        raise invalid_request("end", "end must be after start")
    await market.symbol_info(symbol)
    if exchange is not None and exchange != market.exchange_of(symbol):
        raise invalid_request("exchange", f"the stored data is from {market.exchange_of(symbol)}")
    if market.stored_range(symbol, timeframe) is None:
        raise DomainError(
            ErrorInfo(
                code="no_data",
                message="No candles are stored for this market.",
                hint=f"call download_data for {symbol} {timeframe} first",
                location="symbol",
            )
        )
    step = TIMEFRAME_MS[timeframe]
    first -= first % step
    last -= last % step
    cutoff = api.guard.cutoff_for(symbol, timeframe) if api.guard.holdout_pct() > 0 else None
    if cutoff is not None:
        last = min(last, cutoff)
    served = serve_timeframe(first, last, timeframe) if first < last else timeframe
    stored = market.read_stored(symbol, timeframe, first, last) if first < last else []
    bars = resample(stored, timeframe, served)
    return StoredCandlesOut(
        exchange=market.exchange_of(symbol),
        symbol=symbol,
        timeframe=served,
        requested_timeframe=timeframe,
        resampled_from=None if served == timeframe else timeframe,
        start=first,
        end=last,
        holdout_cutoff=cutoff,
        count=len(bars),
        candles=[
            StoredCandleOut(
                time=bar.time,
                open=str(bar.open),
                high=str(bar.high),
                low=str(bar.low),
                close=str(bar.close),
                volume=str(bar.volume),
            )
            for bar in bars
        ],
    )


def symbol_out(info: SymbolInfo) -> SymbolOut:
    notional = info.notional
    return SymbolOut(
        symbol=info.symbol,
        venue=info.venue,
        asset_class=info.asset_class,
        status=info.status,
        base_asset=info.base_asset,
        quote_asset=info.quote_asset,
        tick_size=str(info.price_filter.tick_size),
        lot_step=str(info.lot_size.step_size),
        min_notional=None if notional is None else str(notional.min_notional),
    )


@router.get(
    "/symbols",
    response_model=list[SymbolOut],
    summary="Symbols of every venue; asset_class is crypto, stock, etf or index",
)
async def list_symbols(api: ApiDep, asset_class: str | None = None) -> list[SymbolOut]:
    if asset_class is not None and asset_class not in ASSET_CLASSES:
        raise shape_error("asset_class", f"asset_class must be one of {', '.join(ASSET_CLASSES)}")
    infos = await api.services.market.list_symbols(asset_class)
    return [symbol_out(info) for info in infos]


@router.post(
    "/symbols",
    response_model=SymbolOut,
    status_code=201,
    summary="Add a Yahoo stock, ETF or index ticker (read-only for live trading)",
)
async def add_symbol(api: ApiDep, body: AddSymbolIn) -> SymbolOut:
    info = await api.services.market.add_yahoo_symbol(body.symbol, body.asset_class)
    return symbol_out(info)
