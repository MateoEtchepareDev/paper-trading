"""F25 A2, A4 and A5 on the futures backtest.

Hand numbers (BTCUSDT, table A, 20x isolated unless said otherwise):
- Funding (A2): long 0.1 BTC from hour 0 (entered at 50,000). A funding point of +0.0001 at
  hour 5 charges size x mark x rate = 0.1 x 50,000 x 0.0001 = 0.50 to the long; the wallet is
  9,995 - 0.50 = 9,994.50. A short 0.1 BTC with the same point receives 0.50.
- Reduce-only (A4): a reduce-only sell with no open position does not open a short; it is
  refused, so no position exists and the equity stays at 10,000.
- Brackets (A5): table B has 1% MMR in bracket 1 (not 0.4%). Its liquidation price for the
  20x isolated long is (250 - 5,000) / (0.1 x (0.01 - 1)) = 47,979.80, not 47,690.76, and
  the bracket digest differs, so the fingerprint differs.
"""

from decimal import Decimal

import pytest

from application.f25_support import (
    TABLE_B,
    at,
    book,
    build,
    funding_at,
    market_order,
    request,
    series,
)
from papertrading.application.guard import attempt_key
from papertrading.application.runs import RunStatus

BUY = {0: [market_order("BUY", "0.1")]}
SELL = {0: [market_order("SELL", "0.1")]}
RATE = "0.0001"


async def test_funding_charges_a_long_at_the_mark_price() -> None:
    backtests = build(at(BUY), funding=[funding_at(5, RATE)])
    record = await backtests.execute(request(leverage=20, margin_mode="ISOLATED"))

    assert record.status is RunStatus.DONE
    assert record.metrics is not None
    assert record.metrics.funding_paid == pytest.approx(0.5, abs=1e-9)
    assert record.metrics.funding_received == pytest.approx(0.0, abs=1e-9)
    assert float(record.equity_curve[-1].equity) == pytest.approx(9994.5, abs=1e-6)


async def test_funding_pays_a_short_the_same_amount_in_reverse() -> None:
    backtests = build(at(SELL), funding=[funding_at(5, RATE)])
    record = await backtests.execute(request(leverage=20, margin_mode="ISOLATED"))

    assert record.metrics is not None
    assert record.metrics.funding_received == pytest.approx(0.5, abs=1e-9)
    assert record.metrics.funding_paid == pytest.approx(0.0, abs=1e-9)


async def test_reduce_only_with_no_position_opens_nothing() -> None:
    plan = {0: [market_order("SELL", "0.1", reduce_only=True)]}
    record = await build(at(plan)).execute(request(leverage=20, margin_mode="ISOLATED"))

    assert record.status is RunStatus.DONE
    assert record.fills == []
    assert record.futures is not None
    assert record.futures["positions"] == []
    assert float(record.equity_curve[-1].equity) == pytest.approx(10000.0, abs=1e-6)


async def test_different_brackets_change_the_liquidation_and_the_fingerprint() -> None:
    crash = {5: (50000.0, 50000.0, 47000.0, 47000.0)}
    plain = build(at(BUY), marks=series(changes=crash), trades=series(changes=crash))
    edited = build(
        at(BUY),
        marks=series(changes=crash),
        trades=series(changes=crash),
        brackets=lambda: book(TABLE_B),
    )
    a = await plain.execute(request(leverage=20, margin_mode="ISOLATED"))
    b = await edited.execute(request(leverage=20, margin_mode="ISOLATED"))

    assert a.futures is not None and b.futures is not None
    assert a.futures["bracket_digest"] != b.futures["bracket_digest"]
    assert a.fingerprint != b.fingerprint
    [event] = b.futures["liquidations"]
    assert abs(Decimal(event["price"]) - Decimal("47979.80")) < Decimal("0.01")


def test_a_futures_request_is_a_different_attempt_from_the_same_spot_request() -> None:
    spot = request(market="spot", leverage=None, margin_mode=None, position_mode=None)
    futures = request(market="futures", leverage=20, margin_mode="ISOLATED")

    assert attempt_key(spot) != attempt_key(futures)
