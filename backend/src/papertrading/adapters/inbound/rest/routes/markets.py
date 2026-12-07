"""Markets: the tradable symbols and one symbol's filters, fees, price and top of book."""

from fastapi import APIRouter

from papertrading.adapters.inbound.rest.context import ApiDep
from papertrading.adapters.inbound.rest.paper import paper_trading
from papertrading.adapters.inbound.rest.schemas import MarketOut
from papertrading.domain.errors import fmt_decimal

router = APIRouter()


@router.get("/markets", response_model=list[str], summary="Tradable symbols")
async def list_markets(api: ApiDep) -> list[str]:
    trading, _ = paper_trading(api)
    return await trading.listing()


@router.get("/markets/{symbol}", response_model=MarketOut, summary="One symbol: price, book, rules")
async def get_market(api: ApiDep, symbol: str) -> MarketOut:
    trading, _ = paper_trading(api)
    view = await trading.market(symbol.upper())
    info = view.info
    notional = info.notional.min_notional if info.notional is not None else None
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
        stream=str(view.stream),
        bids=[[fmt_decimal(p), fmt_decimal(q)] for p, q in view.bids],
        asks=[[fmt_decimal(p), fmt_decimal(q)] for p, q in view.asks],
    )
