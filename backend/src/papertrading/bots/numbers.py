"""Bot numbers as Binance shows them, computed from a run's fills (pure, no I/O).

- grid: grid profit (completed buy-sell pairs, matched first in, first out, after fees), floating
  P&L (the rest of the total), total P&L, APR (annualised on the runtime), runtime and the number
  of matched trades;
- DCA: rounds completed (each time the position returns to flat), the average entry of the open
  round, the DCA orders filled in the open round, and the total P&L.

Fees: a buy's fee in base reduces the base received; a fee in quote is paid from the quote."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from papertrading.domain.models import Fill, Side

MS_PER_YEAR = Decimal(365 * 86_400_000)
ZERO = Decimal(0)


@dataclass(frozen=True, slots=True)
class GridNumbers:
    grid_profit: Decimal
    floating_pnl: Decimal
    total_pnl: Decimal
    apr: Decimal
    runtime_ms: int
    matched_trades: int
    base_held: Decimal


@dataclass(frozen=True, slots=True)
class DcaNumbers:
    rounds_completed: int
    average_entry: Decimal | None
    dca_filled: int
    base_held: Decimal
    total_pnl: Decimal


@dataclass(slots=True)
class _Lot:
    qty: Decimal
    price: Decimal
    fee_per_unit: Decimal


def _fee_parts(fill: Fill, base: str) -> tuple[Decimal, Decimal]:
    """(fee in base, fee in quote) of one fill."""
    if fill.commission_asset == base:
        return fill.commission, ZERO
    return ZERO, fill.commission


def _apr(total: Decimal, initial: Decimal, runtime_ms: int) -> Decimal:
    if runtime_ms <= 0 or initial <= 0:
        return ZERO
    return total / initial * MS_PER_YEAR / Decimal(runtime_ms)


def grid_numbers(
    fills: Sequence[Fill],
    base: str,
    *,
    final_equity: Decimal,
    initial: Decimal,
    started: int,
    ended: int,
) -> GridNumbers:
    lots: list[_Lot] = []
    grid_profit = ZERO
    matched = 0
    for fill in sorted(fills, key=lambda f: (f.time, f.trade_id)):
        fee_base, fee_quote = _fee_parts(fill, base)
        if fill.side is Side.BUY:
            net = fill.qty - fee_base
            if net <= 0:
                continue
            lots.append(_Lot(net, fill.price, fee_base * fill.price / net))
            continue
        remaining = fill.qty
        sell_fee = fee_quote / fill.qty if fill.qty > 0 else ZERO
        while remaining > 0 and lots:
            lot = lots[0]
            piece = min(lot.qty, remaining)
            grid_profit += piece * (fill.price - lot.price) - piece * (lot.fee_per_unit + sell_fee)
            matched += 1
            lot.qty -= piece
            remaining -= piece
            if lot.qty <= 0:
                lots.pop(0)
    held = sum((lot.qty for lot in lots), ZERO)
    total = final_equity - initial
    runtime = max(0, ended - started)
    return GridNumbers(
        grid_profit=grid_profit,
        floating_pnl=total - grid_profit,
        total_pnl=total,
        apr=_apr(total, initial, runtime),
        runtime_ms=runtime,
        matched_trades=matched,
        base_held=held,
    )


def dca_numbers(
    fills: Sequence[Fill],
    base: str,
    *,
    final_equity: Decimal,
    initial: Decimal,
    dust: Decimal,
) -> DcaNumbers:
    rounds = 0
    held = ZERO
    cost = ZERO
    buys_in_round = 0
    for fill in sorted(fills, key=lambda f: (f.time, f.trade_id)):
        fee_base, fee_quote = _fee_parts(fill, base)
        if fill.side is Side.BUY:
            if held <= dust:
                held, cost, buys_in_round = ZERO, ZERO, 0
            held += fill.qty - fee_base
            cost += fill.quote_qty + fee_quote
            buys_in_round += 1
            continue
        held -= fill.qty
        if held <= dust:
            rounds += 1
            held, cost, buys_in_round = ZERO, ZERO, 0
    average = cost / held if held > dust else None
    return DcaNumbers(
        rounds_completed=rounds,
        average_entry=average,
        dca_filled=max(0, buys_in_round - 1),
        base_held=max(held, ZERO),
        total_pnl=final_equity - initial,
    )
