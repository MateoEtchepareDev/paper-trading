"""Helpers for the paper trading routes: parsing request strings and mapping results to schemas.

Money arrives as decimal strings and leaves as decimal strings, so no float is ever used.
"""

from decimal import Decimal, InvalidOperation

from papertrading.adapters.inbound.rest.context import ApiContext
from papertrading.adapters.inbound.rest.schemas import (
    FillOut,
    LedgerOut,
    LockOut,
    OrderOut,
    PositionOut,
)
from papertrading.application.fee_settings import FeeSettings
from papertrading.application.ports import LedgerRow
from papertrading.application.trading import PositionRow, Trading
from papertrading.application.wallets import WalletService
from papertrading.domain.errors import DomainError, ErrorInfo, fmt_decimal, shape_error
from papertrading.domain.models import Fill, Order


def _unavailable() -> DomainError:
    return DomainError(
        ErrorInfo(
            code="trading_unavailable",
            message="Paper trading is not available in this build.",
            hint="Start the app with the paper trading services wired",
        )
    )


def paper_trading(api: ApiContext) -> tuple[Trading, WalletService]:
    trading, wallets = api.services.trading, api.services.wallets
    if trading is None or wallets is None:
        raise _unavailable()
    return trading, wallets


def fee_settings(api: ApiContext) -> FeeSettings:
    if api.services.fees is None:
        raise _unavailable()
    return api.services.fees


def parse_decimal(name: str, value: str | None) -> Decimal | None:
    if value is None:
        return None
    try:
        parsed = Decimal(value)
    except (InvalidOperation, ValueError):
        raise shape_error(name, f"{name} must be a decimal number, got {value!r}") from None
    if not parsed.is_finite():
        raise shape_error(name, f"{name} must be a finite number")
    return parsed


def _fmt(value: Decimal | None) -> str | None:
    return None if value is None else fmt_decimal(value)


def order_out(order: Order, lock: tuple[str, Decimal] | None) -> OrderOut:
    return OrderOut(
        order_id=order.order_id,
        client_order_id=order.client_order_id,
        symbol=order.symbol,
        side=str(order.side),
        type=str(order.type),
        status=str(order.status),
        time_in_force=None if order.time_in_force is None else str(order.time_in_force),
        orig_qty=fmt_decimal(order.orig_qty),
        orig_quote_order_qty=_fmt(order.orig_quote_order_qty),
        executed_qty=fmt_decimal(order.executed_qty),
        cummulative_quote_qty=fmt_decimal(order.cummulative_quote_qty),
        price=_fmt(order.price),
        stop_price=_fmt(order.stop_price),
        trailing_delta=order.trailing_delta,
        order_list_id=order.order_list_id,
        source=str(order.source),
        source_id=order.source_id,
        time=order.time,
        update_time=order.update_time,
        locked=None if lock is None else LockOut(asset=lock[0], amount=fmt_decimal(lock[1])),
        close_position=order.close_position,
        good_till_date=order.good_till_date,
    )


def fill_out(fill: Fill) -> FillOut:
    return FillOut(
        trade_id=fill.trade_id,
        order_id=fill.order_id,
        symbol=fill.symbol,
        side=str(fill.side),
        price=fmt_decimal(fill.price),
        qty=fmt_decimal(fill.qty),
        quote_qty=fmt_decimal(fill.quote_qty),
        commission=fmt_decimal(fill.commission),
        commission_asset=fill.commission_asset,
        is_maker=fill.is_maker,
        time=fill.time,
    )


def position_out(row: PositionRow) -> PositionOut:
    return PositionOut(
        asset=row.asset,
        quantity=fmt_decimal(row.quantity),
        avg_cost=_fmt(row.avg_cost),
        last_price=_fmt(row.last_price),
        value_usdt=_fmt(row.value),
        unrealized_usdt=_fmt(row.unrealized),
        realized_usdt=fmt_decimal(row.realized),
    )


def ledger_out(row: LedgerRow) -> LedgerOut:
    return LedgerOut(
        entry_id=row.entry_id,
        time=row.time,
        wallet=row.wallet,
        kind=row.kind,
        asset=row.asset,
        free_delta=fmt_decimal(row.free_delta),
        locked_delta=fmt_decimal(row.locked_delta),
        order_id=row.order_id,
        trade_id=row.trade_id,
        note=row.note,
    )
