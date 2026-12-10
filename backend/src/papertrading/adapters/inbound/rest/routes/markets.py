"""Markets: the tradable symbols, the 24h tickers, one symbol's filters, fees, price, book, recent
trades and candles. Bad symbols, timeframes and limits give codes with hints."""

from decimal import Decimal

from fastapi import APIRouter

from papertrading.adapters.inbound.rest.context import ApiDep
from papertrading.adapters.inbound.rest.paper import paper_trading
from papertrading.adapters.inbound.rest.schemas import (
    CandleOut,
    MarketOut,
    PublicTradeOut,
    TickerOut,
)
from papertrading.application import futures_requests as futures
from papertrading.application.ports import Ticker
from papertrading.application.tickers import TIMEFRAME_MS
from papertrading.domain.errors import fmt_decimal, shape_error
from papertrading.domain.exchange.book import PublicTrade
from papertrading.domain.models import Candle

router = APIRouter()
BOOK_LEVELS = 20


def _in_range(name: str, value: int, low: int, high: int) -> int:
    if not low <= value <= high:
        raise shape_error(name, f"{name} must be a whole number from {low} to {high}")
    return value


def _timeframe(value: str) -> str:
    if value not in TIMEFRAME_MS:
        raise shape_error("timeframe", f"timeframe must be one of {', '.join(TIMEFRAME_MS)}")
    return value


def _opt(value: Decimal | None) -> str | None:
    return None if value is None else fmt_decimal(value)


def _ticker_out(ticker: Ticker) -> TickerOut:
    return TickerOut(
        symbol=ticker.symbol,
        last_price=fmt_decimal(ticker.last),
        change_pct=_opt(ticker.change_pct),
        high=_opt(ticker.high),
        low=_opt(ticker.low),
        quote_volume=_opt(ticker.quote_volume),
    )


def _trade_out(trade: PublicTrade) -> PublicTradeOut:
    return PublicTradeOut(
        trade_id=trade.trade_id,
        time=trade.time,
        price=fmt_decimal(trade.price),
        qty=fmt_decimal(trade.qty),
        taker_side=str(trade.taker_side),
    )


def _candle_out(candle: Candle) -> CandleOut:
    def num(value: float) -> str:
        return fmt_decimal(Decimal(repr(value)))

    return CandleOut(
        time=candle.t,
        open=num(candle.o),
        high=num(candle.h),
        low=num(candle.l),
        close=num(candle.c),
        volume=num(candle.v),
    )


@router.get("/markets", response_model=list[str], summary="Tradable symbols")
async def list_markets(api: ApiDep) -> list[str]:
    trading, _ = paper_trading(api)
    return await trading.listing()


@router.get(
    "/markets/tickers",
    response_model=list[TickerOut],
    summary="24h tickers of one quote asset, by quote volume (cached 10 s)",
)
async def list_tickers(
    api: ApiDep, quote: str = "USDT", search: str = "", limit: int = 200
) -> list[TickerOut]:
    trading, _ = paper_trading(api)
    _in_range("limit", limit, 1, 500)
    suffix = quote.strip().upper()
    if not suffix.isalnum():
        raise shape_error("quote", "quote must be an asset such as USDT, FDUSD or BTC")
    needle = search.strip().upper()
    rows = [
        t
        for t in await trading.all_tickers()
        if t.symbol.endswith(suffix) and len(t.symbol) > len(suffix) and needle in t.symbol
    ]
    rows.sort(key=lambda t: t.quote_volume or Decimal(0), reverse=True)
    return [_ticker_out(t) for t in rows[:limit]]


@router.get(
    "/markets/{symbol}/trades", response_model=list[PublicTradeOut], summary="Recent trades"
)
async def list_trades(api: ApiDep, symbol: str, limit: int = 50) -> list[PublicTradeOut]:
    trading, _ = paper_trading(api)
    _in_range("limit", limit, 1, 100)
    trades = await trading.public_trades(symbol.upper(), limit)
    return [_trade_out(t) for t in trades]


@router.get(
    "/markets/{symbol}/candles",
    response_model=list[CandleOut],
    summary="Closed candles from the exchange (not stored for backtests)",
)
async def list_candles(
    api: ApiDep, symbol: str, timeframe: str = "1h", limit: int = 500
) -> list[CandleOut]:
    trading, _ = paper_trading(api)
    frame = _timeframe(timeframe)
    _in_range("limit", limit, 1, 1000)
    candles = await trading.candles(symbol.upper(), frame, limit)
    return [_candle_out(c) for c in candles]


@router.get("/markets/{symbol}", response_model=MarketOut, summary="One symbol: price, book, rules")
async def get_market(api: ApiDep, symbol: str, market: str = "spot") -> MarketOut:
    """With market=futures the book and stream state are the futures book stream's (the rules
    and fees are the symbol's spot ones, which the futures rules share)."""
    trading, _ = paper_trading(api)
    view = await trading.market(symbol.upper(), BOOK_LEVELS)
    info = view.info
    notional = info.notional.min_notional if info.notional is not None else None
    bids, asks, stream = view.bids, view.asks, str(view.stream)
    if futures.check_market(market) == "futures":
        book, state = await futures.service(api.services.futures).book(info.symbol)
        bids = () if book is None else book.bids[:BOOK_LEVELS]
        asks = () if book is None else book.asks[:BOOK_LEVELS]
        stream = str(state)
    return MarketOut(
        symbol=info.symbol,
        status=info.status,
        last_price=None if view.last_price is None else fmt_decimal(view.last_price),
        tick_size=fmt_decimal(info.price_filter.tick_size),
        step_size=fmt_decimal(info.lot_size.step_size),
        min_qty=fmt_decimal(info.lot_size.min_qty),
        min_notional=None if notional is None else fmt_decimal(notional),
        maker_fee=fmt_decimal(view.fees.maker),
        taker_fee=fmt_decimal(view.fees.taker),
        stream=stream,
        bids=[[fmt_decimal(p), fmt_decimal(q)] for p, q in bids],
        asks=[[fmt_decimal(p), fmt_decimal(q)] for p, q in asks],
    )
