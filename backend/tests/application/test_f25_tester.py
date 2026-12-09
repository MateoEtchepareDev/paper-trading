"""F25 phase A tester: gaps the builder left, each expected number worked out by hand.

Shared numbers (BTCUSDT, taker fee 0.1%, USDT wallet, 20x isolated unless said otherwise):
- Market fill of q BTC at p: fee = 0.001 x q x p. Opening IM = notional / leverage.
- A3 re-derivation (isolated, long 0.1 from 50,000, bracket 1: MMR 0.4%, cum 0):
  inputs read from f25_support.TABLE_A and the A3 fixture: wallet 10,000, fee 5, IM 250,
  mark low 47,000 at hour 5.
  LP = (250 - 5,000) / (0.1 x (0.004 - 1)) = 4,750 / 0.0996 = 47,690.76
  clearance = 0.1 x 47,690.76 x 0.004 = 19.08; realised = 0.1 x (47,690.76 - 50,000) = -230.92
  wallet = 10,000 - 5 - 250 + 250 - 230.92 - 19.08 = 9,745.00
  Cross (wallet 295 after the fee): LP = 4,705 / 0.0996 = 47,238.96
  realised = -276.10; remaining = 295 - 276.10 = 18.90 = MM at LP (0.1 x 47,238.96 x 0.004 = 18.90).
"""

from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

import pytest
from domain.fixtures import BTCUSDT

from application.f25_support import (
    TABLE_A,
    at,
    book,
    build,
    funding_at,
    market_order,
    request,
    series,
)
from papertrading.application.runs import RunStatus
from papertrading.domain.errors import DomainError
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.futures import MarginMode, PositionMode
from papertrading.domain.exchange.futures_account import FuturesAccount
from papertrading.domain.models import OrderRequest, OrderStatus, OrderType, Side, TimeInForce

D = Decimal
CRASH = {5: (50000.0, 50000.0, 47000.0, 47000.0)}
GAP = {5: (46000.0, 46500.0, 45000.0, 45500.0)}
BUY = {0: [market_order("BUY", "0.1")]}
FUNDING = "0.0001"


def near(actual: object, expected: str, tol: str = "0.005") -> None:
    assert abs(D(str(actual)) - D(expected)) <= D(tol), f"{actual} != {expected}"


def acct(
    quote: str = "10000",
    leverage: int = 20,
    margin: MarginMode = MarginMode.ISOLATED,
    mode: PositionMode = PositionMode.ONE_WAY,
) -> FuturesAccount:
    return FuturesAccount(
        {"BTCUSDT": BTCUSDT},
        book(TABLE_A),
        FeeSchedule(),
        "USDT",
        D(quote),
        leverage=leverage,
        margin_mode=margin,
        position_mode=mode,
    )


def market(side: Side, qty: str, leg: str = "BOTH", reduce_only: bool = False) -> OrderRequest:
    return OrderRequest(
        "BTCUSDT",
        side,
        OrderType.MARKET,
        quantity=D(qty),
        position_side=leg,
        reduce_only=reduce_only,
    )


def fill_now(a: FuturesAccount, req: OrderRequest, price: str) -> None:
    order = a.place(req, D(price), 0)
    assert req.quantity is not None
    a.apply_fill(order.order_id, D(price), req.quantity, False, 0)


async def run_plan(
    plan: Mapping[int, Sequence[Mapping[str, object]]],
    *,
    marks: Sequence[Any] | None = None,
    trades: Sequence[Any] | None = None,
    funding: Sequence[Any] = (),
    **overrides: object,
) -> Any:
    backtests = build(
        at(plan),
        marks=marks,
        trades=trades,
        funding=list(funding),
        brackets=lambda: book(TABLE_A),
    )
    return await backtests.execute(request(**overrides))


# A3 re-derived by hand, to the cent, from the fixture inputs above.
async def test_a3_isolated_long_liquidation_matches_the_hand_numbers() -> None:
    record = await run_plan(BUY, marks=series(changes=CRASH), trades=series(), leverage=20)

    assert record.status is RunStatus.DONE and record.futures is not None
    [event] = record.futures["liquidations"]
    assert D(event["price"]).quantize(D("0.01")) == D("47690.76")
    assert D(event["clearance_fee"]).quantize(D("0.01")) == D("19.08")
    assert D(event["realised"]).quantize(D("0.01")) == D("-230.92")
    assert float(record.equity_curve[-1].equity) == pytest.approx(9745.00, abs=0.005)


async def test_a3_cross_long_wallet_keeps_18_90_at_the_hand_liquidation_price() -> None:
    record = await run_plan(
        BUY,
        marks=series(changes=CRASH),
        trades=series(),
        leverage=20,
        margin_mode="CROSS",
        initial_quote=D("300"),
    )

    assert record.futures is not None
    [event] = record.futures["liquidations"]
    assert D(event["price"]).quantize(D("0.01")) == D("47238.96")
    assert D(event["realised"]).quantize(D("0.01")) == D("-276.10")
    remaining = D("295") + D(event["realised"])
    assert remaining.quantize(D("0.01")) == D("18.90")
    assert float(record.equity_curve[-1].equity) == pytest.approx(18.90, abs=0.005)


# Hedge mode: LONG and SHORT legs at once, each with its own margin, LP and funding.
def test_hedge_legs_have_their_own_margin_and_liquidation_price() -> None:
    # LONG 0.1 at 50,000: IM 250, fee 5. SHORT 0.05 at 50,000: IM 125, fee 2.5.
    # Wallet 10,000 - 5 - 2.5 = 9,992.50; locked 375.
    # LONG LP = (250 - 5,000) / (0.1 x 0.004 - 0.1) = 4,750 / 0.0996 = 47,690.76
    # SHORT LP = (125 + 2,500) / (0.05 x 0.004 + 0.05) = 2,625 / 0.0502 = 52,290.84
    # Check: at the SHORT LP, balance 125 - 0.05 x 2,290.84 = 10.46 = MM 0.05 x 52,290.84 x 0.004.
    a = acct(mode=PositionMode.HEDGE)
    fill_now(a, market(Side.BUY, "0.1", leg="LONG"), "50000")
    fill_now(a, market(Side.SELL, "0.05", leg="SHORT"), "50000")

    assert a.wallet.balance("USDT").total == D("9992.5")
    assert a.wallet.balance("USDT").locked == D("375")
    long_view, short_view = a.views("BTCUSDT", D("50000"))
    near(long_view.liquidation_price, "47690.76")
    near(short_view.liquidation_price, "52290.84")
    assert long_view.margin == D("250") and short_view.margin == D("125")


def test_hedge_funding_is_charged_and_paid_per_leg() -> None:
    # Rate 0.0001 at mark 50,000: LONG pays 0.1 x 50,000 x 0.0001 = 0.50 (margin 250 to 249.50);
    # SHORT receives 0.05 x 50,000 x 0.0001 = 0.25 (margin 125 to 125.25). Net -0.25.
    # Wallet 9,992.50 - 0.50 + 0.25 = 9,992.25.
    # LONG LP = (249.50 - 5,000) / -0.0996 = 47,695.78;
    # SHORT LP = (125.25 + 2,500) / 0.0502 = 52,295.82.
    a = acct(mode=PositionMode.HEDGE)
    fill_now(a, market(Side.BUY, "0.1", leg="LONG"), "50000")
    fill_now(a, market(Side.SELL, "0.05", leg="SHORT"), "50000")

    net = a.apply_funding("BTCUSDT", D(FUNDING), D("50000"), 5)

    assert net == D("-0.25")
    assert a.wallet.balance("USDT").total == D("9992.25")
    long_view, short_view = a.views("BTCUSDT", D("50000"))
    assert long_view.margin == D("249.5") and short_view.margin == D("125.25")
    near(long_view.liquidation_price, "47695.78")
    near(short_view.liquidation_price, "52295.82")


def test_hedge_refuses_a_both_leg_and_a_one_way_mode_change_with_a_leg_open() -> None:
    a = acct(mode=PositionMode.HEDGE)
    with pytest.raises(DomainError) as caught:
        a.place(market(Side.BUY, "0.1", leg="BOTH"), D("50000"), 0)
    assert caught.value.info.code == "position_invalid"

    fill_now(a, market(Side.BUY, "0.1", leg="LONG"), "50000")
    with pytest.raises(DomainError) as mode:
        a.set_position_mode(PositionMode.ONE_WAY)
    assert mode.value.info.code == "mode_change_refused"
    assert mode.value.info.location == "position_mode"


# Position-mode and margin-mode changes: refused while a position or an open order exists.
def test_position_mode_change_refused_with_a_position() -> None:
    a = acct()
    fill_now(a, market(Side.BUY, "0.1"), "50000")
    with pytest.raises(DomainError) as caught:
        a.set_position_mode(PositionMode.HEDGE)
    assert caught.value.info.code == "mode_change_refused"


def test_position_and_margin_mode_changes_refused_with_only_an_open_order() -> None:
    # A resting LIMIT BUY 0.1 at 40,000 locks 0.1 x 40,000 / 20 = 200; no position exists.
    a = acct()
    a.place(
        OrderRequest(
            "BTCUSDT",
            Side.BUY,
            OrderType.LIMIT,
            quantity=D("0.1"),
            price=D("40000"),
            time_in_force=TimeInForce.GTC,
        ),
        D("50000"),
        0,
    )
    assert a.wallet.balance("USDT").locked == D("200")
    with pytest.raises(DomainError) as position:
        a.set_position_mode(PositionMode.HEDGE)
    assert position.value.info.code == "mode_change_refused"
    with pytest.raises(DomainError) as margin:
        a.set_margin_mode("BTCUSDT", MarginMode.CROSS)
    assert margin.value.info.code == "mode_change_refused"
    assert margin.value.info.location == "margin_mode"


def test_position_mode_changes_once_the_open_order_is_cancelled() -> None:
    a = acct()
    order = a.place(
        OrderRequest(
            "BTCUSDT",
            Side.BUY,
            OrderType.LIMIT,
            quantity=D("0.1"),
            price=D("40000"),
            time_in_force=TimeInForce.GTC,
        ),
        D("50000"),
        0,
    )
    a.cancel(order.order_id, 1)
    a.set_position_mode(PositionMode.HEDGE)
    assert a.position_mode is PositionMode.HEDGE


# Reduce-only on an open position.
def test_reduce_only_partly_closes_and_keeps_the_rest() -> None:
    # Long 0.1 at 50,000: IM 250, fee 5, wallet 9,995. Reduce-only SELL 0.04 at 51,000:
    # realised 0.04 x 1,000 = 40; fee 0.001 x 0.04 x 51,000 = 2.04; margin released 250 x 0.4 = 100.
    # Wallet 9,995 + 40 - 2.04 = 10,032.96; left 0.06 with margin 150.
    a = acct()
    fill_now(a, market(Side.BUY, "0.1"), "50000")
    fill_now(a, market(Side.SELL, "0.04", reduce_only=True), "51000")

    [view] = a.views("BTCUSDT", D("51000"))
    assert view.size == D("0.06") and view.entry == D("50000") and view.margin == D("150")
    assert a.wallet.balance("USDT").total == D("10032.96")
    assert a.wallet.balance("USDT").locked == D("150")


def test_oversized_reduce_only_is_capped_to_close_and_never_flips() -> None:
    # From 0.06 left at 50,000 (margin 150, wallet 10,032.96 after the first step):
    # a reduce-only SELL of 1.0 at 52,000 fills only 0.06: realised 0.06 x 2,000 = 120;
    # fee 0.001 x 0.06 x 52,000 = 3.12; the 150 margin is released.
    # Wallet 10,032.96 + 120 - 3.12 = 10,149.84; no position (no short appears).
    a = acct()
    fill_now(a, market(Side.BUY, "0.1"), "50000")
    fill_now(a, market(Side.SELL, "0.04", reduce_only=True), "51000")
    order = a.place(market(Side.SELL, "1.0", reduce_only=True), D("52000"), 2)
    a.apply_fill(order.order_id, D("52000"), D("1.0"), False, 2)

    assert a.positions("BTCUSDT") == []
    assert a.wallet.balance("USDT").total == D("10149.84")
    assert a.wallet.balance("USDT").locked == D("0")
    assert a.order(order.order_id).executed_qty == D("0.06")
    assert a.order(order.order_id).status is OrderStatus.CANCELED


def test_resting_reduce_only_order_is_cancelled_when_the_position_closes_first() -> None:
    # Long 0.1 at 50,000. A resting reduce-only LIMIT SELL 0.1 at 52,000 locks nothing.
    # A plain MARKET SELL 0.1 at 51,000 closes the long first: realised 100; fee 5.10.
    # Wallet 9,995 + 100 - 5.10 = 10,089.90; the resting reduce-only order is cancelled.
    a = acct()
    fill_now(a, market(Side.BUY, "0.1"), "50000")
    resting = a.place(
        OrderRequest(
            "BTCUSDT",
            Side.SELL,
            OrderType.LIMIT,
            quantity=D("0.1"),
            price=D("52000"),
            time_in_force=TimeInForce.GTC,
            reduce_only=True,
        ),
        D("50000"),
        1,
    )
    fill_now(a, market(Side.SELL, "0.1"), "51000")

    assert a.open_orders("BTCUSDT") == []
    assert a.order(resting.order_id).status is OrderStatus.CANCELED
    assert a.wallet.balance("USDT").total == D("10089.90")


def test_reduce_only_that_would_grow_the_position_is_refused_at_placement() -> None:
    a = acct()
    fill_now(a, market(Side.BUY, "0.1"), "50000")
    with pytest.raises(DomainError) as caught:
        a.place(market(Side.BUY, "0.05", reduce_only=True), D("50000"), 1)
    assert caught.value.info.code == "reduce_only_grows_position"


# One-way flip: a sell larger than the long closes it and opens a short.
def test_one_way_sell_larger_than_the_long_flips_to_a_short() -> None:
    # Step 1, close: the long 0.1 at 50,000 is sold at 51,000: realised 0.1 x 1,000 = 100.
    # Step 2, open: the other 0.15 is a short at 51,000: IM 0.15 x 51,000 / 20 = 382.50.
    # Fee on the whole 0.25 fill: 0.001 x 0.25 x 51,000 = 12.75.
    # Wallet 9,995 + 100 - 12.75 = 10,082.25; locked 382.50; free 9,699.75.
    a = acct()
    fill_now(a, market(Side.BUY, "0.1"), "50000")
    fill_now(a, market(Side.SELL, "0.25"), "51000")

    [view] = a.views("BTCUSDT", D("51000"))
    assert view.side.value == "BOTH"
    assert view.size == D("-0.15") and view.entry == D("51000") and view.margin == D("382.5")
    assert a.wallet.balance("USDT").total == D("10082.25")
    assert a.wallet.balance("USDT").locked == D("382.5")
    kinds = [(row.kind, row.amount) for row in a.ledger()]
    assert ("realised_pnl", D("100")) in kinds
    assert ("fee", D("-12.75")) in kinds


# Leverage change refused above the bracket cap for the notional.
def test_leverage_change_is_refused_above_the_bracket_cap_for_the_notional() -> None:
    # Long 1.2 at 50,000: notional 60,000 is in bracket 2 (50,000 to 250,000, max 100x).
    # IM 60,000 / 20 = 3,000; fee 0.001 x 1.2 x 50,000 = 60; wallet 100,000 - 60 = 99,940.
    a = acct(quote="100000")
    fill_now(a, market(Side.BUY, "1.2"), "50000")
    with pytest.raises(DomainError) as caught:
        a.set_leverage("BTCUSDT", 125)
    assert caught.value.info.code == "leverage_above_bracket"
    assert caught.value.info.location == "leverage"
    with pytest.raises(DomainError):
        a.set_leverage("BTCUSDT", 101)
    a.set_leverage("BTCUSDT", 100)
    assert a.leverage("BTCUSDT") == 100


def test_125x_is_accepted_on_a_flat_symbol_and_in_the_first_bracket() -> None:
    a = acct()
    a.set_leverage("BTCUSDT", 125)
    assert a.leverage("BTCUSDT") == 125


# Backtests: funding timing, sign and price.
async def test_a_position_opened_after_a_funding_time_pays_nothing_for_it() -> None:
    # Funding 0.0001 at hour 5. Buy at hour 6, filled at hour 7. Flat at the funding time.
    # Wallet 10,000 - 5 = 9,995; no funding.
    record = await run_plan({6: [market_order("BUY", "0.1")]}, funding=[funding_at(5, FUNDING)])

    assert record.metrics is not None
    assert record.metrics.funding_paid == pytest.approx(0.0, abs=1e-9)
    assert record.metrics.funding_received == pytest.approx(0.0, abs=1e-9)
    assert float(record.equity_curve[-1].equity) == pytest.approx(9995.0, abs=1e-6)


async def test_a_position_closed_before_a_funding_time_pays_nothing_for_it() -> None:
    # Buy at hour 0 (fill 1), sell at hour 2 (fill 3). Funding at hour 5 finds it flat.
    # Fees 5 + 5 = 10; wallet 9,990.
    record = await run_plan(
        {0: [market_order("BUY", "0.1")], 2: [market_order("SELL", "0.1")]},
        funding=[funding_at(5, FUNDING)],
    )

    assert record.metrics is not None
    assert record.metrics.funding_paid == pytest.approx(0.0, abs=1e-9)
    assert float(record.equity_curve[-1].equity) == pytest.approx(9990.0, abs=1e-6)


async def test_a_negative_rate_makes_the_long_receive() -> None:
    # Long 0.1 at 50,000; rate -0.0002 at hour 5: cash = -0.1 x 50,000 x -0.0002 = +1.00.
    # Wallet 9,995 + 1 = 9,996.
    record = await run_plan(BUY, funding=[funding_at(5, "-0.0002")])

    assert record.metrics is not None
    assert record.metrics.funding_received == pytest.approx(1.0, abs=1e-9)
    assert record.metrics.funding_paid == pytest.approx(0.0, abs=1e-9)
    assert float(record.equity_curve[-1].equity) == pytest.approx(9996.0, abs=1e-6)


async def test_funding_is_charged_on_the_mark_price_not_the_last_price() -> None:
    # Last price stays 50,000; the mark candle at hour 5 is 52,000 (o = h = l = c).
    # Funding = 0.1 x 52,000 x 0.0001 = 0.52 paid (not 0.50 on last).
    # Wallet 9,995 - 0.52 = 9,994.48; the end mark is 50,000, so no unrealised P&L left.
    mark_52 = {5: (52000.0, 52000.0, 52000.0, 52000.0)}
    record = await run_plan(
        BUY,
        marks=series(changes=mark_52),
        trades=series(),
        funding=[funding_at(5, FUNDING)],
    )

    assert record.metrics is not None
    assert record.metrics.funding_paid == pytest.approx(0.52, abs=1e-9)
    assert float(record.equity_curve[-1].equity) == pytest.approx(9994.48, abs=1e-6)


async def test_a_hedge_backtest_funds_each_leg_and_reports_both() -> None:
    # LONG 0.1 and SHORT 0.05 at 50,000. Fees 5 + 2.5. Funding 0.0001 at hour 5:
    # LONG pays 0.50; SHORT receives 0.25. Funding paid 0.50, received 0.25.
    # Wallet 10,000 - 7.5 - 0.5 + 0.25 = 9,992.25.
    plan = {
        0: [
            market_order("BUY", "0.1", position_side="LONG"),
            market_order("SELL", "0.05", position_side="SHORT"),
        ]
    }
    record = await run_plan(
        plan,
        funding=[funding_at(5, FUNDING)],
        position_mode="HEDGE",
        margin_mode="ISOLATED",
    )

    assert record.status is RunStatus.DONE and record.metrics is not None
    assert float(record.equity_curve[-1].equity) == pytest.approx(9992.25, abs=1e-6)
    assert record.futures is not None
    assert len(record.futures["positions"]) == 2


async def test_hedge_metrics_report_funding_paid_and_received_per_leg() -> None:
    # Expected by hand: funding_paid 0.50 (LONG), funding_received 0.25 (SHORT).
    plan = {
        0: [
            market_order("BUY", "0.1", position_side="LONG"),
            market_order("SELL", "0.05", position_side="SHORT"),
        ]
    }
    record = await run_plan(
        plan,
        funding=[funding_at(5, FUNDING)],
        position_mode="HEDGE",
        margin_mode="ISOLATED",
    )

    assert record.metrics is not None
    assert record.metrics.funding_paid == pytest.approx(0.5, abs=1e-9)
    assert record.metrics.funding_received == pytest.approx(0.25, abs=1e-9)


# Liquidation edge cases on the mark candle.
async def test_mark_low_through_the_liquidation_price_liquidates_even_if_last_does_not() -> None:
    # Trades stay at 50,000 all run; only the mark candle at hour 5 dips to 47,000 (below LP
    # 47,690.76). The liquidation is on the mark: closed at 47,690.76, clearance 19.08,
    # wallet 9,745.
    record = await run_plan(BUY, marks=series(changes=CRASH), trades=series())

    assert record.futures is not None
    [event] = record.futures["liquidations"]
    assert D(event["price"]).quantize(D("0.01")) == D("47690.76")
    assert D(event["clearance_fee"]).quantize(D("0.01")) == D("19.08")
    assert float(record.equity_curve[-1].equity) == pytest.approx(9745.0, abs=0.005)


async def test_a_gap_through_the_liquidation_price_closes_at_the_liquidation_price() -> None:
    # The mark candle at hour 5 opens at 46,000, below LP 47,690.76, and trades down to 45,000.
    # Spec approximation: closed at LP, not at the gap price. Realised -230.92; clearance 19.08.
    record = await run_plan(BUY, marks=series(changes=GAP), trades=series())

    assert record.futures is not None
    [event] = record.futures["liquidations"]
    assert D(event["price"]).quantize(D("0.01")) == D("47690.76")
    assert D(event["realised"]).quantize(D("0.01")) == D("-230.92")
    assert float(record.equity_curve[-1].equity) == pytest.approx(9745.0, abs=0.005)


# Trigger type: a stop on the mark price and on the last price, when they differ.
STOP_PLAN = {
    0: [market_order("BUY", "0.1")],
    2: [{"side": "SELL", "type": "STOP_LOSS", "quantity": "0.1", "stop_price": "48000"}],
}
# Mark dips to 47,500 at hour 4 (below the stop 48,000); the trades stay at 50,000.
# Leverage 5 keeps the LP far away: IM 1,000, LP = (1,000 - 5,000) / -0.0996 = 40,160.64.
MARK_DIP = {4: (50000.0, 50000.0, 47500.0, 47600.0)}


async def test_a_stop_on_the_mark_price_triggers_on_the_mark_candle() -> None:
    # Fill at the stop price 48,000 (the open 50,000 is above it, so the stop price is used).
    # Realised 0.1 x (48,000 - 50,000) = -200; fees 5 + 4.80.
    # Wallet 10,000 - 5 - 200 - 4.80 = 9,790.20.
    record = await run_plan(
        STOP_PLAN,
        marks=series(changes=MARK_DIP),
        trades=series(),
        leverage=5,
        trigger_price_type="MARK",
    )

    stops = [o for o in record.orders if o.type is OrderType.STOP_LOSS]
    assert [o.status for o in stops] == [OrderStatus.FILLED]
    assert float(record.equity_curve[-1].equity) == pytest.approx(9790.20, abs=1e-6)


async def test_a_stop_on_the_last_price_does_not_trigger_on_the_mark_dip() -> None:
    # Same mark dip, trade price stays 50,000: the LAST stop never triggers. The stop stays
    # open and the long is still held, so the end equity is 10,000 - 5 = 9,995
    # (the mark is back at 50,000 by the end).
    record = await run_plan(
        STOP_PLAN,
        marks=series(changes=MARK_DIP),
        trades=series(),
        leverage=5,
        trigger_price_type="LAST",
    )

    stops = [o for o in record.orders if o.type is OrderType.STOP_LOSS]
    assert [o.status for o in stops] == [OrderStatus.NEW]
    assert record.futures is not None
    assert len(record.futures["positions"]) == 1
    assert float(record.equity_curve[-1].equity) == pytest.approx(9995.0, abs=1e-6)


# Flip and reduce-only in a backtest.
async def test_a_backtest_flip_closes_the_long_then_opens_the_short() -> None:
    # Long 0.1 at 50,000 (fill at hour 1). At hour 2 sell 0.25; it fills at hour 3's open 51,000.
    # Realised 100; fee 12.75; short 0.15 at 51,000 (IM 382.50). Wallet 10,082.25.
    # Ends at mark 50,000: the short is up 0.15 x 1,000 = 150. Equity 10,232.25.
    flip = {3: (51000.0, 51000.0, 51000.0, 51000.0)}
    record = await run_plan(
        {0: [market_order("BUY", "0.1")], 2: [market_order("SELL", "0.25")]},
        marks=series(changes=flip),
        trades=series(changes=flip),
    )

    assert record.futures is not None
    assert len(record.futures["positions"]) == 1
    assert float(record.equity_curve[-1].equity) == pytest.approx(10232.25, abs=1e-6)


async def test_a_reduce_only_sell_larger_than_the_long_fills_the_position_only() -> None:
    # Long 0.1 at 50,000; reduce-only SELL 1.0 at hour 2 fills 0.1 at 50,000 (hour 3 open).
    # Fees 5 + 5 = 10; realised 0. Wallet 9,990; no position; the order does not stay open.
    record = await run_plan(
        {
            0: [market_order("BUY", "0.1")],
            2: [market_order("SELL", "1.0", reduce_only=True)],
        }
    )

    assert record.futures is not None
    assert record.futures["positions"] == []
    assert float(record.equity_curve[-1].equity) == pytest.approx(9990.0, abs=1e-6)
    reduce = [o for o in record.orders if o.reduce_only]
    assert [o.status for o in reduce] == [OrderStatus.CANCELED]
