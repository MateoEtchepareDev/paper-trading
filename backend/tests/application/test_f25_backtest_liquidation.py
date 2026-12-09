"""F25 A3: a scripted mark path liquidates a 20x long, isolated and cross.

Hand numbers (BTCUSDT, bracket 1: 125x max, MMR 0.4%, cum 0; taker fee 0.1%):
- Buy 0.1 BTC at 50,000 on the first candle; it fills at the next open (50,000).
  Notional 5,000; initial margin 5,000 / 20 = 250; entry fee 0.1% of 5,000 = 5.
- Isolated: the position's wallet is its 250 margin. Liquidation price (one long leg):
  LP = (balance - size x entry) / (size x (MMR - 1)) = (250 - 5,000) / -0.0996 = 47,690.76.
  The mark low of hour 5 is 47,000, below LP, so the position closes at 47,690.76.
  Realised P&L = 0.1 x (47,690.76 - 50,000) = -230.92.
  Wallet afterwards: 10,000 - 5 (entry fee) - 250 (margin lost) = 9,745.
- Cross: the whole wallet backs the position. Start 300, entry fee 5, wallet 295.
  LP = (295 - 5,000) / -0.0996 = 47,238.96. Realised = 0.1 x (47,238.96 - 50,000) = -276.10.
  The wallet keeps 295 - 276.10 = 18.90 = maintenance margin at LP (0.1 x 47,238.96 x 0.004),
  which is the independent check that cross keeps the remainder.
- No crash: the same position at a flat 50,000 mark ends at equity 10,000 - 5 = 9,995.
"""

from decimal import Decimal

import pytest

from application.f25_support import at, build, market_order, request, series
from papertrading.application.runs import RunStatus

CRASH = {5: (50000.0, 50000.0, 47000.0, 47000.0)}
MMR = Decimal("0.004")
SIZE = Decimal("0.1")
ENTRY = Decimal("50000")
BUY = {0: [market_order("BUY", "0.1")]}


def liquidation_price(balance: Decimal) -> Decimal:
    return (balance - SIZE * ENTRY) / (SIZE * (MMR - 1))


def crash_run(**overrides: object):  # type: ignore[no-untyped-def]
    backtests = build(at(BUY), marks=series(changes=CRASH), trades=series(changes=CRASH))
    return backtests.execute(request(**overrides))


async def test_isolated_20x_long_is_closed_at_its_liquidation_price() -> None:
    record = await crash_run(leverage=20, margin_mode="ISOLATED")

    assert record.status is RunStatus.DONE
    assert record.futures is not None
    [event] = record.futures["liquidations"]
    lp = liquidation_price(Decimal(250))
    assert abs(Decimal(event["price"]) - lp) < Decimal("0.01")
    assert abs(Decimal(event["realised"]) - SIZE * (lp - ENTRY)) < Decimal("0.01")
    assert abs(Decimal(event["clearance_fee"]) - SIZE * lp * MMR) < Decimal("0.01")
    assert Decimal(event["bad_debt"]) == 0
    assert record.metrics is not None
    assert record.metrics.liquidations == 1
    assert float(record.equity_curve[-1].equity) == pytest.approx(9745.0, abs=0.01)
    assert record.futures["positions"] == []


async def test_isolated_liquidation_tracks_the_leverage_used() -> None:
    record = await crash_run(leverage=20, margin_mode="ISOLATED")

    assert record.metrics is not None
    assert record.metrics.max_leverage_used == pytest.approx(0.50025, abs=1e-4)
    assert record.metrics.trades_all.trades == 0  # a liquidation is not a strategy round trip


async def test_cross_20x_long_is_closed_and_the_wallet_keeps_what_remains() -> None:
    record = await crash_run(leverage=20, margin_mode="CROSS", initial_quote=Decimal("300"))

    assert record.status is RunStatus.DONE
    assert record.futures is not None
    [event] = record.futures["liquidations"]
    lp = liquidation_price(Decimal(295))
    assert abs(Decimal(event["price"]) - lp) < Decimal("0.01")
    remaining = Decimal(295) + Decimal(event["realised"])
    maintenance = SIZE * lp * MMR
    assert abs(remaining - maintenance) < Decimal("0.01")
    assert float(record.equity_curve[-1].equity) == pytest.approx(float(remaining), abs=0.01)
    assert record.metrics is not None
    assert record.metrics.liquidations == 1


async def test_a_mark_path_that_stays_above_the_price_does_not_liquidate() -> None:
    record = await build(at(BUY)).execute(request(leverage=20, margin_mode="ISOLATED"))

    assert record.status is RunStatus.DONE
    assert record.futures is not None
    assert record.futures["liquidations"] == []
    assert record.metrics is not None
    assert record.metrics.liquidations == 0
    assert float(record.equity_curve[-1].equity) == pytest.approx(9995.0, abs=0.01)
