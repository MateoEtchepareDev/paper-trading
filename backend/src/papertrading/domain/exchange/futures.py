"""F25 USDⓈ-M futures domain: positions, modes, margins, liquidation price, funding, reduce-only.

Position size is signed, as Binance's positionAmt: positive is long, negative is short.
"""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from papertrading.domain.errors import DomainError, fmt_decimal, shape_error, would_trigger_error
from papertrading.domain.exchange.brackets import Bracket, BracketTable
from papertrading.domain.exchange.futures_errors import FuturesErrorCode, futures_error
from papertrading.domain.models import Side

_ZERO = Decimal("0")


class PositionSide(StrEnum):
    BOTH = "BOTH"
    LONG = "LONG"
    SHORT = "SHORT"


class MarginMode(StrEnum):
    CROSS = "CROSS"
    ISOLATED = "ISOLATED"


class PositionMode(StrEnum):
    ONE_WAY = "ONE_WAY"
    HEDGE = "HEDGE"


@dataclass(frozen=True, slots=True)
class FuturesPosition:
    symbol: str
    side: PositionSide
    size: Decimal
    entry_price: Decimal
    isolated_margin: Decimal = _ZERO

    def __post_init__(self) -> None:
        if self.side is PositionSide.LONG and self.size < _ZERO:
            raise _position_error(self.symbol, "size", "a LONG leg needs size 0 or more")
        if self.side is PositionSide.SHORT and self.size > _ZERO:
            raise _position_error(self.symbol, "size", "a SHORT leg needs size 0 or less")
        if self.size != _ZERO and self.entry_price <= _ZERO:
            raise _position_error(self.symbol, "entry_price", "entry price must be above 0")
        if self.isolated_margin < _ZERO:
            raise _position_error(
                self.symbol, "isolated_margin", "isolated margin must not be negative"
            )

    @property
    def is_open(self) -> bool:
        return self.size != _ZERO


def _position_error(symbol: str, location: str, hint: str) -> DomainError:
    return futures_error(
        FuturesErrorCode.POSITION_INVALID, f"Invalid position on {symbol}.", hint, location
    )


def notional(size: Decimal, price: Decimal) -> Decimal:
    return abs(size) * price


def unrealised_pnl(position: FuturesPosition, mark: Decimal) -> Decimal:
    if not position.is_open:
        return _ZERO
    return position.size * (mark - position.entry_price)


def maintenance_margin(table: BracketTable, notional_value: Decimal) -> Decimal:
    b = table.bracket_for(notional_value)
    return notional_value * b.mmr - b.cum


def initial_margin(notional_value: Decimal, leverage: int) -> Decimal:
    _check_leverage_value("", leverage)
    return notional_value / Decimal(leverage)


def _check_leverage_value(symbol: str, leverage: int) -> None:
    if leverage < 1:
        raise futures_error(
            FuturesErrorCode.LEVERAGE_INVALID,
            "Leverage must be at least 1.",
            f"{symbol or 'symbol'} leverage is {leverage}; use a whole number from 1",
            "leverage",
        )


def check_leverage(table: BracketTable, leverage: int, notional_value: Decimal) -> None:
    _check_leverage_value(table.symbol, leverage)
    b = table.bracket_for(notional_value)
    if leverage > b.max_leverage:
        cap = "open" if b.cap is None else fmt_decimal(b.cap)
        raise futures_error(
            FuturesErrorCode.LEVERAGE_ABOVE_BRACKET,
            "Leverage is too high for this position size.",
            (
                f"{table.symbol} allows up to {b.max_leverage}x for notional "
                f"{fmt_decimal(notional_value)} (bracket {fmt_decimal(b.floor)} to {cap}); "
                "lower the leverage or the size"
            ),
            "leverage",
        )


def margin_ratio(maintenance: Decimal, margin_balance: Decimal) -> Decimal:
    if margin_balance <= _ZERO:
        return Decimal("Infinity")
    return maintenance / margin_balance


def funding_cash_flow(size: Decimal, mark: Decimal, rate: Decimal) -> Decimal:
    """Cash to the account at a funding time: negative when the position pays."""
    return -size * mark * rate


def change_margin_mode(
    symbol: str,
    current: MarginMode,
    requested: MarginMode,
    positions: Sequence[FuturesPosition],
    symbols_with_open_orders: Collection[str],
) -> MarginMode:
    if requested is current:
        return current
    has_position = any(p.is_open and p.symbol == symbol for p in positions)
    if has_position or symbol in symbols_with_open_orders:
        raise futures_error(
            FuturesErrorCode.MODE_CHANGE_REFUSED,
            "Margin type cannot be changed if there exists open orders or positions.",
            f"close the {symbol} position and cancel its open orders first",
            "margin_mode",
        )
    return requested


def change_position_mode(
    current: PositionMode,
    requested: PositionMode,
    positions: Sequence[FuturesPosition],
    open_order_count: int,
) -> PositionMode:
    if requested is current:
        return current
    if any(p.is_open for p in positions) or open_order_count > 0:
        raise futures_error(
            FuturesErrorCode.MODE_CHANGE_REFUSED,
            "Position mode cannot be changed if there exists open orders or positions.",
            "close all positions and cancel all open orders first",
            "position_mode",
        )
    return requested


def _reduces(position_size: Decimal, side: Side) -> bool:
    return (position_size > _ZERO and side is Side.SELL) or (
        position_size < _ZERO and side is Side.BUY
    )


def reduce_only_quantity(position_size: Decimal, side: Side, quantity: Decimal) -> Decimal:
    """Quantity a reduce-only order may fill now: capped at the position size, never a flip."""
    if quantity <= _ZERO:
        raise shape_error("quantity", "quantity must be greater than 0")
    if position_size == _ZERO:
        raise futures_error(
            FuturesErrorCode.REDUCE_ONLY_NO_POSITION,
            "Reduce-only order rejected: there is no position to reduce.",
            "send without reduce_only to open a position",
            "reduce_only",
        )
    if not _reduces(position_size, side):
        raise futures_error(
            FuturesErrorCode.REDUCE_ONLY_GROWS,
            "Reduce-only order rejected: it would grow the position.",
            f"a {side} order would add to the position; use the opposite side to reduce it",
            "reduce_only",
        )
    return min(quantity, abs(position_size))


def reduce_only_survives(position_size: Decimal, side: Side) -> bool:
    """False when a resting reduce-only order must be cancelled (position gone or not reducing)."""
    return position_size != _ZERO and _reduces(position_size, side)


def _solve(
    legs: Sequence[FuturesPosition],
    brackets: Sequence[Bracket],
    balance: Decimal,
    other_tmm: Decimal,
    other_upnl: Decimal,
) -> Decimal | None:
    numerator = balance - other_tmm + other_upnl
    denominator = _ZERO
    for leg, b in zip(legs, brackets, strict=True):
        numerator += b.cum - leg.size * leg.entry_price
        denominator += abs(leg.size) * b.mmr - leg.size
    if denominator == _ZERO:
        return None
    return numerator / denominator


def liquidation_price(
    table: BracketTable,
    legs: Sequence[FuturesPosition],
    balance: Decimal,
    margin_mode: MarginMode,
    other_tmm: Decimal = _ZERO,
    other_upnl: Decimal = _ZERO,
) -> Decimal | None:
    """Liquidation price of the legs, Binance's formula with the bracket recomputed as needed.

    balance: the isolated margin of the one leg (isolated), or the cross wallet balance (cross).
    other_tmm and other_upnl: the other contracts' maintenance margin and unrealised P&L
    (cross only; ignored and 0 when isolated). Returns None when there is no position and 0
    when the price would be at or below zero.
    """
    open_legs = [p for p in legs if p.is_open]
    if not open_legs:
        return None
    for leg in open_legs:
        if leg.symbol != table.symbol:
            raise _position_error(leg.symbol, "symbol", f"table is for {table.symbol}")
    if margin_mode is MarginMode.ISOLATED:
        if len(open_legs) != 1:
            raise _position_error(
                table.symbol, "legs", "isolated margin is per position: pass one leg"
            )
        other_tmm = _ZERO
        other_upnl = _ZERO
    brackets: list[Bracket] = [
        table.bracket_for(notional(leg.size, leg.entry_price)) for leg in open_legs
    ]
    for _ in range(len(table.brackets) + 1):
        lp = _solve(open_legs, brackets, balance, other_tmm, other_upnl)
        if lp is None:
            return None
        if lp <= _ZERO:
            return _ZERO
        following: list[Bracket] = [table.bracket_for(notional(leg.size, lp)) for leg in open_legs]
        if following == brackets:
            return lp
        brackets = following
    raise _position_error(table.symbol, "legs", "liquidation price did not settle on a bracket")


@dataclass(frozen=True, slots=True)
class LiquidationSettlement:
    close_price: Decimal
    realised_pnl: Decimal
    clearance_fee: Decimal
    margin_left: Decimal


def settle_liquidation(
    table: BracketTable,
    position: FuturesPosition,
    close_price: Decimal,
    margin_mode: MarginMode,
    balance: Decimal,
) -> LiquidationSettlement:
    """Close at the liquidation price. Isolated: the remaining maintenance margin is charged as
    the clearance fee, so the margin ends at 0. Cross: the wallet keeps what remains."""
    realised = unrealised_pnl(position, close_price)
    if margin_mode is MarginMode.ISOLATED:
        fee = maintenance_margin(table, notional(position.size, close_price))
        return LiquidationSettlement(close_price, realised, fee, balance + realised - fee)
    return LiquidationSettlement(close_price, realised, _ZERO, balance + realised)


GTD_MIN_LEAD_MS = 600_000  # F26: goodTillDate must be more than 600 s ahead of now
GTD_MAX_MS = 253_402_300_799_000  # the last instant Binance accepts (9999-12-31 23:59:59 UTC)


def good_till_date_ms(raw: int, now: int) -> int:
    """The expiry of a GTD order: the milliseconds are dropped, and it must be more than 600 s
    after `now` and before the last accepted instant."""
    expiry = raw // 1000 * 1000
    if expiry <= now + GTD_MIN_LEAD_MS:
        raise shape_error(
            "goodTillDate", "goodTillDate must be more than 600 seconds after the current time"
        )
    if expiry >= GTD_MAX_MS:
        raise shape_error("goodTillDate", "goodTillDate must be before 253402300799000")
    return expiry


def check_activation(side: Side, activation: Decimal, latest: Decimal) -> None:
    """A trailing stop's activation price must not be crossed: a SELL needs it above the latest
    price, a BUY below it (-2021)."""
    crossed = activation <= latest if side is Side.SELL else activation >= latest
    if crossed:
        want = "above" if side is Side.SELL else "below"
        raise would_trigger_error(
            f"activationPrice {fmt_decimal(activation)} is already crossed by the latest price "
            f"{fmt_decimal(latest)}; a {side} trailing stop needs it {want} the latest price"
        )
