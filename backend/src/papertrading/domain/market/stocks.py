"""Stock, ETF and index symbols from Yahoo: the venue's exchange rules, fee presets and the seed
list. Stocks trade in whole shares, to the cent, with a 1 USD minimum order, and have no order
book here, so only market and limit orders are listed."""

import re
from decimal import Decimal

from papertrading.domain.errors import DomainError, ErrorInfo
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.symbols import (
    LotSizeFilter,
    NotionalFilter,
    PriceFilter,
    SymbolInfo,
)
from papertrading.domain.market.calendar import ETF, INDEX, STOCK
from papertrading.domain.models import OrderType

VENUE_YAHOO = "yahoo"
QUOTE_ASSET = "USD"
TICK = Decimal("0.01")
FEE_STOCK_ZERO = "stock_zero"
FEE_STOCK_BPS = "stock_bps"
FEE_PRESETS = (FEE_STOCK_ZERO, FEE_STOCK_BPS)
SEED_TICKERS: tuple[tuple[str, str], ...] = (
    ("SPY", ETF),
    ("QQQ", ETF),
    ("AAPL", STOCK),
    ("MSFT", STOCK),
    ("^GSPC", INDEX),
)
_TICKER = re.compile(r"^\^?[A-Z][A-Z0-9.\-]{0,9}$")
_STOCK_ORDER_TYPES = frozenset({OrderType.MARKET, OrderType.LIMIT})


def valid_ticker(ticker: str) -> bool:
    return _TICKER.fullmatch(ticker) is not None


def stock_symbol(ticker: str, asset_class: str) -> SymbolInfo:
    index = asset_class == INDEX
    return SymbolInfo(
        symbol=ticker,
        base_asset=ticker,
        quote_asset=QUOTE_ASSET,
        status="INDEX" if index else "TRADING",
        base_precision=0,
        quote_precision=2,
        order_types=_STOCK_ORDER_TYPES,
        oco_allowed=False,
        oto_allowed=False,
        price_filter=PriceFilter(min_price=TICK, max_price=Decimal("0"), tick_size=TICK),
        lot_size=LotSizeFilter(min_qty=Decimal("1"), max_qty=Decimal("0"), step_size=Decimal("1")),
        market_lot_size=None,
        notional=NotionalFilter(
            min_notional=Decimal("1"),
            apply_min_to_market=True,
            max_notional=Decimal("0"),
            apply_max_to_market=False,
            avg_price_mins=0,
        ),
        venue=VENUE_YAHOO,
        asset_class=asset_class,
    )


def seed_symbols() -> dict[str, SymbolInfo]:
    return {ticker: stock_symbol(ticker, asset) for ticker, asset in SEED_TICKERS}


def stock_fee(preset: str, bps: Decimal | None = None) -> FeeSchedule:
    """The fee of a stock symbol: zero, or a flat rate in basis points given by the person."""
    if preset == FEE_STOCK_BPS:
        if bps is None or bps < 0:
            raise ValueError("stock_bps needs a non-negative rate in basis points")
        rate = bps / Decimal("10000")
        return FeeSchedule(maker=rate, taker=rate)
    return FeeSchedule(maker=Decimal("0"), taker=Decimal("0"))


LIVE_HINT = "Yahoo data is delayed and has no order book; backtest only"


def refuse_live(info: SymbolInfo | None) -> None:
    """Live runs, bots and agent sessions do not run on Yahoo symbols."""
    if info is not None and info.venue == VENUE_YAHOO:
        raise live_refusal(info.symbol)


def live_refusal(symbol: str) -> DomainError:
    return DomainError(
        ErrorInfo(
            code="live_unavailable",
            message=f"{symbol} cannot run live.",
            hint=LIVE_HINT,
            location="symbol",
        )
    )
