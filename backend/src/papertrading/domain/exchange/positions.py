"""Average cost and realised P&L per base asset, rebuilt from the fills in order.

The quantity held comes from the wallet (it includes starting balances); this module only
tells the average cost of what was bought with paper orders and the realised P&L of the sells.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.models import Fill, Side

_ZERO = Decimal("0")


@dataclass(frozen=True, slots=True)
class PositionState:
    asset: str
    quote: str
    qty: Decimal
    avg_cost: Decimal
    realized: Decimal


@dataclass(slots=True)
class _Holding:
    quote: str
    qty: Decimal = _ZERO
    cost: Decimal = _ZERO
    realized: Decimal = _ZERO


def _apply(holding: _Holding, fill: Fill, info: SymbolInfo) -> None:
    fee_in_base = fill.commission_asset == info.base_asset
    fee_in_quote = fill.commission_asset == info.quote_asset
    if fill.side is Side.BUY:
        holding.qty += fill.qty - (fill.commission if fee_in_base else _ZERO)
        holding.cost += fill.quote_qty + (fill.commission if fee_in_quote else _ZERO)
        return
    avg = holding.cost / holding.qty if holding.qty > _ZERO else _ZERO
    proceeds = fill.quote_qty - (fill.commission if fee_in_quote else _ZERO)
    holding.realized += proceeds - avg * fill.qty
    holding.qty -= fill.qty
    holding.cost -= avg * fill.qty
    if holding.qty <= _ZERO:
        holding.qty = _ZERO
        holding.cost = _ZERO


def build_positions(
    fills: Sequence[Fill], symbols: Mapping[str, SymbolInfo]
) -> dict[str, PositionState]:
    holdings: dict[str, _Holding] = {}
    for fill in fills:
        info = symbols[fill.symbol]
        holding = holdings.setdefault(info.base_asset, _Holding(info.quote_asset))
        _apply(holding, fill, info)
    return {
        asset: PositionState(
            asset=asset,
            quote=h.quote,
            qty=h.qty,
            avg_cost=h.cost / h.qty if h.qty > _ZERO else _ZERO,
            realized=h.realized,
        )
        for asset, h in holdings.items()
    }


def realized_by_quote(
    fills: Sequence[Fill], symbols: Mapping[str, SymbolInfo]
) -> dict[str, Decimal]:
    totals: dict[str, Decimal] = {}
    for position in build_positions(fills, symbols).values():
        totals[position.quote] = totals.get(position.quote, _ZERO) + position.realized
    return totals
