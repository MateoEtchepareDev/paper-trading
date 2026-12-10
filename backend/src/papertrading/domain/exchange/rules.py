from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from papertrading.domain.errors import (
    ErrorCode,
    filter_error,
    fmt_decimal,
    not_required_error,
    order_type_not_allowed_error,
    shape_error,
    symbol_not_trading_error,
    unknown_symbol_error,
)
from papertrading.domain.exchange.symbols import (
    LotSizeFilter,
    NotionalFilter,
    PriceFilter,
    SymbolInfo,
)
from papertrading.domain.models import (
    FUTURES_ONLY_TYPES,
    LIMIT_TYPES,
    OrderRequest,
    OrderType,
    Side,
    TimeInForce,
)

_ZERO = Decimal("0")
_HUNDRED = Decimal("100")
MAX_NUM_ORDERS = 200
MAX_NUM_ALGO_ORDERS = 5


def validate_order(req: OrderRequest, info: SymbolInfo, ref_price: Decimal) -> None:
    _require_positive(ref_price, "ref_price")
    _check_symbol(req, info)
    if req.type not in info.order_types:
        allowed = ", ".join(sorted(info.order_types))
        raise order_type_not_allowed_error(req.type, info.symbol, allowed)
    if req.price is not None:
        _check_price(req.price, info.price_filter, "price")
    if req.stop_price is not None:
        _check_price(req.stop_price, info.price_filter, "stop_price")
    if req.quantity is not None:
        _check_quantity(req.quantity, info, req.type)
    if info.notional is not None:
        _check_notional(req, info, info.notional, ref_price)


def check_spot_request(req: OrderRequest) -> None:
    """Refuses what Binance spot does not have: GTD, and the futures-only stop-market types."""
    if req.time_in_force is TimeInForce.GTD:
        raise shape_error("timeInForce", "spot has no GTD; use GTC, IOC or FOK")
    if req.type in FUTURES_ONLY_TYPES:
        raise order_type_not_allowed_error(req.type, req.symbol, "spot order types")
    if req.attached_take_profit is not None or req.attached_stop_loss is not None:
        raise not_required_error(
            "takeProfit", "attached take profit and stop loss are futures only"
        )


def would_take(req: OrderRequest, best_bid: Decimal, best_ask: Decimal) -> bool:
    if req.type is not OrderType.LIMIT_MAKER or req.price is None:
        return False
    if req.side is Side.BUY:
        return req.price >= best_ask
    return req.price <= best_bid


def round_price(p: Decimal, f: PriceFilter) -> Decimal:
    return _floor_step(p, f.min_price, f.tick_size)


def round_qty(q: Decimal, f: LotSizeFilter) -> Decimal:
    return _floor_step(q, f.min_qty, f.step_size)


def qty_for_quote(quote: Decimal, price: Decimal, info: SymbolInfo) -> Decimal:
    _require_positive(quote, "quote_order_qty")
    _require_positive(price, "price")
    return _market_quantity(quote / price, Side.BUY, price, info)


def qty_for_percent(
    pct: Decimal, free: Decimal, side: Side, price: Decimal, info: SymbolInfo
) -> Decimal:
    if not (_ZERO <= pct <= _HUNDRED):
        raise shape_error("pct", "pct must be between 0 and 100")
    _require_positive(price, "price")
    amount = free * pct / _HUNDRED
    if side is Side.BUY:
        return _market_quantity(amount / price, side, price, info)
    return _market_quantity(amount, side, price, info)


def _require_positive(value: Decimal, name: str) -> None:
    if value <= _ZERO:
        raise shape_error(name, f"{name} must be greater than 0")


def _floor_step(value: Decimal, base: Decimal, step: Decimal) -> Decimal:
    if step <= _ZERO:
        return value
    steps = ((value - base) / step).to_integral_value(rounding=ROUND_FLOOR)
    return base + steps * step


def _ceil_step(value: Decimal, base: Decimal, step: Decimal) -> Decimal:
    if step <= _ZERO:
        return value
    steps = ((value - base) / step).to_integral_value(rounding=ROUND_CEILING)
    return base + steps * step


def _check_symbol(req: OrderRequest, info: SymbolInfo) -> None:
    if req.symbol != info.symbol:
        raise unknown_symbol_error(req.symbol)
    if info.status != "TRADING":
        raise symbol_not_trading_error(info.symbol, info.status)


def _check_price(value: Decimal, f: PriceFilter, location: str) -> None:
    if value < f.min_price:
        hint = (
            f"{location} must be at least {fmt_decimal(f.min_price)}; "
            f"nearest valid: {fmt_decimal(f.min_price)}"
        )
        raise filter_error(ErrorCode.FILTER_PRICE, "PRICE_FILTER", hint, location)
    if f.max_price > _ZERO and value > f.max_price:
        hint = (
            f"{location} must be at most {fmt_decimal(f.max_price)}; "
            f"nearest valid: {fmt_decimal(f.max_price)}"
        )
        raise filter_error(ErrorCode.FILTER_PRICE, "PRICE_FILTER", hint, location)
    if f.tick_size > _ZERO and (value - f.min_price) % f.tick_size != _ZERO:
        down = round_price(value, f)
        up = down + f.tick_size
        hint = (
            f"{location} must be a multiple of tick size {fmt_decimal(f.tick_size)}; "
            f"nearest valid: {fmt_decimal(down)} (down) or {fmt_decimal(up)} (up)"
        )
        raise filter_error(ErrorCode.FILTER_PRICE, "PRICE_FILTER", hint, location)


def _lot_rule(info: SymbolInfo, order_type: OrderType) -> tuple[LotSizeFilter, ErrorCode, str]:
    market = info.market_lot_size
    if order_type is OrderType.MARKET and market is not None and market.step_size > _ZERO:
        return market, ErrorCode.FILTER_MARKET_LOT_SIZE, "MARKET_LOT_SIZE"
    return info.lot_size, ErrorCode.FILTER_LOT_SIZE, "LOT_SIZE"


def _check_quantity(value: Decimal, info: SymbolInfo, order_type: OrderType) -> None:
    lot, code, name = _lot_rule(info, order_type)
    if value < lot.min_qty:
        raise filter_error(
            code,
            name,
            f"quantity must be at least {fmt_decimal(lot.min_qty)}; "
            f"nearest valid: {fmt_decimal(lot.min_qty)}",
            "quantity",
        )
    if lot.max_qty > _ZERO and value > lot.max_qty:
        raise filter_error(
            code,
            name,
            f"quantity must be at most {fmt_decimal(lot.max_qty)}; "
            f"nearest valid: {fmt_decimal(lot.max_qty)}",
            "quantity",
        )
    if lot.step_size > _ZERO and (value - lot.min_qty) % lot.step_size != _ZERO:
        down = round_qty(value, lot)
        up = down + lot.step_size
        raise filter_error(
            code,
            name,
            f"quantity must be a multiple of step size {fmt_decimal(lot.step_size)}; "
            f"nearest valid: {fmt_decimal(down)} (down) or {fmt_decimal(up)} (up)",
            "quantity",
        )


def _check_notional(
    req: OrderRequest, info: SymbolInfo, nf: NotionalFilter, ref_price: Decimal
) -> None:
    is_limit = req.type in LIMIT_TYPES
    unit_price = req.price if is_limit and req.price is not None else ref_price
    if req.quantity is not None:
        value = unit_price * req.quantity
        location = "quantity"
    elif req.quote_order_qty is not None:
        value = req.quote_order_qty
        location = "quote_order_qty"
    else:
        return
    check_min = is_limit or nf.apply_min_to_market
    check_max = is_limit or nf.apply_max_to_market
    quote = info.quote_asset
    if check_min and value < nf.min_notional:
        if location == "quantity":
            lot, _, _ = _lot_rule(info, req.type)
            needed = _ceil_step(nf.min_notional / unit_price, lot.min_qty, lot.step_size)
            hint = (
                f"order value must be at least {fmt_decimal(nf.min_notional)} {quote}; "
                f"increase quantity to at least {fmt_decimal(needed)}"
            )
        else:
            hint = f"quote_order_qty must be at least {fmt_decimal(nf.min_notional)} {quote}"
        raise filter_error(ErrorCode.FILTER_MIN_NOTIONAL, "NOTIONAL", hint, location)
    if check_max and nf.max_notional > _ZERO and value > nf.max_notional:
        hint = f"order value must be at most {fmt_decimal(nf.max_notional)} {quote}"
        raise filter_error(ErrorCode.FILTER_NOTIONAL, "NOTIONAL", hint, location)


def _market_quantity(raw: Decimal, side: Side, price: Decimal, info: SymbolInfo) -> Decimal:
    lot, code, name = _lot_rule(info, OrderType.MARKET)
    qty = round_qty(raw, lot)
    if qty <= _ZERO:
        hint = (
            f"{fmt_decimal(raw)} rounds down to 0 at step size {fmt_decimal(lot.step_size)}; "
            f"minimum quantity is {fmt_decimal(lot.min_qty)}"
        )
        raise filter_error(code, name, hint, "quantity")
    validate_order(
        OrderRequest(symbol=info.symbol, side=side, type=OrderType.MARKET, quantity=qty),
        info,
        price,
    )
    return qty
