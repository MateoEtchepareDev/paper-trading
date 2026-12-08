"""F21 AC4, pure part: the Rebalancing planner, the wake schedule and the 3-coin simulator.

Setup: three coins against USDT. BTCUSDT and ETHUSDT are the shared fixtures; BNBUSDT has a lot
step of 0.001 so that lot-size flooring is visible. Targets BTC 50, ETH 30, BNB 20.
Prices are whole numbers so the numbers below are hand arithmetic. Buys are funded at their IOC
limit (1% above the price, so the wallet can lock it); sells receive the 0.1% taker fee.
"""

from collections.abc import Sequence
from dataclasses import replace
from decimal import Decimal

import pytest
from domain.fixtures import BTCUSDT

from papertrading.bots.rebalance import (
    PlannedOrder,
    SimSettings,
    align,
    hold_value,
    ioc_request,
    plan_rebalance,
    simulate,
    wake_schedule,
)
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.symbols import LotSizeFilter, SymbolInfo
from papertrading.domain.models import Candle, OrderType, Side, TimeInForce

D = Decimal
HOUR = 3_600_000
T0 = 1_700_000_000_000 // HOUR * HOUR
ETHUSDT = replace(BTCUSDT, symbol="ETHUSDT", base_asset="ETH", quote_asset="USDT")
BNBUSDT = replace(
    BTCUSDT,
    symbol="BNBUSDT",
    base_asset="BNB",
    quote_asset="USDT",
    lot_size=LotSizeFilter(min_qty=D("0.001"), max_qty=D("100000"), step_size=D("0.001")),
)
INFOS: dict[str, SymbolInfo] = {"BTCUSDT": BTCUSDT, "ETHUSDT": ETHUSDT, "BNBUSDT": BNBUSDT}
TARGETS: dict[str, Decimal] = {"BTCUSDT": D(50), "ETHUSDT": D(30), "BNBUSDT": D(20)}
ZERO_FEES = FeeSchedule(maker=D(0), taker=D(0))
TAKER = D("0.001")
NO_HOLDINGS = {s: D(0) for s in TARGETS}
# After the initial buy at (20000, 1000, 300): BTC 0.025, ETH 0.3, BNB 0.633, cash 10.1.
HELD = {"BTCUSDT": D("0.025"), "ETHUSDT": D("0.3"), "BNBUSDT": D("0.633")}


def prices(btc: str, eth: str, bnb: str) -> dict[str, Decimal]:
    return {"BTCUSDT": D(btc), "ETHUSDT": D(eth), "BNBUSDT": D(bnb)}


def candle(index: int, close: str) -> Candle:
    return Candle(
        t=T0 + index * HOUR,
        o=float(close),
        h=float(close),
        l=float(close),
        c=float(close),
        v=1.0,
    )


def path(rows: Sequence[tuple[str, str, str]]) -> dict[str, list[Candle]]:
    """Hourly candles for the three coins from (BTC, ETH, BNB) closes."""
    series: dict[str, list[Candle]] = {s: [] for s in TARGETS}
    for index, closes in enumerate(rows):
        for symbol, close in zip(TARGETS, closes, strict=True):
            series[symbol].append(candle(index, close))
    return series


def sides(orders: Sequence[PlannedOrder]) -> list[tuple[str, Side, Decimal]]:
    return [(o.symbol, o.side, o.quantity) for o in orders]


# --- Planner: the initial allocation of 1,000 USDT ---------------------------------------------


def test_initial_allocation_buys_each_coin_to_its_target_in_lot_steps() -> None:
    # Cash 1,000. Targets: BTC 500, ETH 300, BNB 200 at prices 20,000 / 1,000 / 200.
    # BTC: min(500 / 20,000 = 0.025, 1,000 / 20,200) -> 0.025. Limit cost 0.025 * 20,200 = 505.
    # Cash left for buys 495. ETH: min(0.3, 495 / 1,010) -> 0.3. Limit cost 303. Left 192.
    # BNB: min(200 / 200 = 1, 192 / 202 = 0.9504) -> floor to 0.001 = 0.950.
    plan = plan_rebalance(
        TARGETS,
        NO_HOLDINGS,
        prices("20000", "1000", "200"),
        INFOS,
        D(1000),
        D(5),
        TAKER,
        force=True,
    )
    assert plan.triggered
    assert plan.reason == "initial allocation"
    assert sides(plan.orders) == [
        ("BTCUSDT", Side.BUY, D("0.025")),
        ("ETHUSDT", Side.BUY, D("0.3")),
        ("BNBUSDT", Side.BUY, D("0.950")),
    ]


def test_buys_are_floored_to_the_lot_step() -> None:
    # Same cash at BNB 300: 192 / 303 = 0.6336... -> floor to 0.001 = 0.633 (not 0.666).
    plan = plan_rebalance(
        TARGETS,
        NO_HOLDINGS,
        prices("20000", "1000", "300"),
        INFOS,
        D(1000),
        D(5),
        TAKER,
        force=True,
    )
    assert sides(plan.orders)[2] == ("BNBUSDT", Side.BUY, D("0.633"))


# --- Planner: threshold trigger on a drift ------------------------------------------------------


def test_drift_below_the_threshold_holds() -> None:
    # At (20,000 / 1,000 / 300): BTC 500, ETH 300, BNB 189.9, cash 10.1. Value 1,000.
    # BNB share 18.99%, drift -1.01 <= 5: hold, no orders.
    plan = plan_rebalance(
        TARGETS, HELD, prices("20000", "1000", "300"), INFOS, D("10.1"), D(5), TAKER
    )
    assert not plan.triggered
    assert plan.orders == ()
    assert "hold" in plan.reason


def test_drift_above_the_threshold_rebalances_sells_first() -> None:
    # BTC at 22,000: BTC 550, ETH 300, BNB 189.9, cash 10.1. Value 1,050.
    # BTC share 52.38%, drift +2.38 > 2: rebalance. Targets BTC 525, ETH 315, BNB 210.
    # Sell BTC: (550 - 525) / 22,000 = 0.001136 -> 0.00113. Proceeds 0.00113 * 22,000 = 24.86,
    #           less 0.1% fee = 24.83514. Cash 10.1 + 24.83514 = 34.93514.
    # Buy ETH: 15 / 1,000 = 0.015; limit 1,010 * 0.015 = 15.15. Cash 19.78514.
    # Buy BNB: 20.1 / 300 = 0.067; cash 19.78514 / 303 = 0.06529 -> floor 0.065. Limit cost
    #          19.695.
    plan = plan_rebalance(
        TARGETS, HELD, prices("22000", "1000", "300"), INFOS, D("10.1"), D(2), TAKER
    )
    assert plan.triggered
    assert plan.worst == "BTCUSDT"
    assert plan.value == D(1050)
    assert sides(plan.orders) == [
        ("BTCUSDT", Side.SELL, D("0.00113")),
        ("ETHUSDT", Side.BUY, D("0.015")),
        ("BNBUSDT", Side.BUY, D("0.065")),
    ]


def test_orders_below_the_minimum_notional_are_dropped() -> None:
    # BTC at 20,120: BTC 503, ETH 300, BNB 189.9, cash 10.1. Value 1,003. Drift BTC +0.15 > 0.1.
    # Targets: BTC 501.5 (trim 1.5 USDT = 0.00007 BTC, notional 1.41 < 5: dropped);
    # ETH 300.9 (add 0.9 USDT, notional 0.9 < 5: dropped);
    # BNB 200.6 (add 10.7): cash 10.1 / 303 = 0.0333 -> 0.033, notional 9.9 >= 5: kept.
    plan = plan_rebalance(
        TARGETS, HELD, prices("20120", "1000", "300"), INFOS, D("10.1"), D("0.1"), TAKER
    )
    assert plan.triggered
    assert sides(plan.orders) == [("BNBUSDT", Side.BUY, D("0.033"))]


def test_ioc_request_is_a_limit_through_the_reference_price() -> None:
    plan = plan_rebalance(
        TARGETS,
        NO_HOLDINGS,
        prices("20000", "1000", "200"),
        INFOS,
        D(1000),
        D(5),
        TAKER,
        force=True,
    )
    buy = ioc_request(plan.orders[0])
    assert buy.type is OrderType.LIMIT
    assert buy.time_in_force is TimeInForce.IOC
    assert buy.price == D(20200)  # 20,000 * 1.01
    assert buy.quantity == D("0.025")
    sell = ioc_request(PlannedOrder("BTCUSDT", Side.SELL, D("0.001"), D(20000)))
    assert sell.price == D(19800)  # 20,000 * 0.99


# --- Wake schedule -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("trigger", "interval", "expected"),
    [
        ("threshold", "1d", ("1h", 1)),
        ("time", "30m", ("15m", 2)),
        ("time", "4h", ("4h", 1)),
        ("time", "8h", ("4h", 2)),
        ("time", "1d", ("1d", 1)),
        ("time", "3d", ("1d", 3)),
        ("time", "28d", ("1d", 28)),
    ],
)
def test_wake_schedule_maps_the_interval_to_a_timeframe_and_a_counter(
    trigger: str, interval: str, expected: tuple[str, int]
) -> None:
    assert wake_schedule(trigger, interval) == expected


# --- Simulator: 3 coins, hand-computed path (zero fees unless stated) ----------------------------

# Hourly closes (BTC, ETH, BNB):
#   t0 (20000, 1000, 300)  initial allocation: BTC 0.025, ETH 0.3, BNB 0.633; cash 10.1
#   t1 (22000, 1000, 300)  BTC share 52.38%, drift +2.38 > 2: rebalance at a decision wake
#                          (sell BTC 0.00113; buy ETH 0.015; buy BNB 0.065; cash 0.46)
#   t2 (22000, 1000, 300)  drift below 2: hold
#   t3 (24000, 1100, 330)  drift below 2: hold
# Holdings after t1: BTC 0.02387, ETH 0.315, BNB 0.698, cash 0.46.
# Value at t3: 0.02387 * 24,000 = 572.88; 0.315 * 1,100 = 346.5; 0.698 * 330 = 230.34;
#              cash 0.46. Total 1,150.18.
# Buy and hold: 0.025 * 24,000 = 600; 0.3 * 1,100 = 330; 0.633 * 330 = 208.89; cash 10.1.
#               Total 1,148.99.
# P&L 150.18; against buy and hold +1.19.
PATH = [
    ("20000", "1000", "300"),
    ("22000", "1000", "300"),
    ("22000", "1000", "300"),
    ("24000", "1100", "330"),
]


def settings(every: int = 1, threshold: str = "2") -> SimSettings:
    return SimSettings(
        targets=TARGETS,
        threshold=D(threshold),
        every=every,
        investment=D(1000),
        quote="USDT",
        fees=ZERO_FEES,
    )


def test_threshold_trigger_rebalances_and_beats_buy_and_hold_by_hand_numbers() -> None:
    result = simulate(path(PATH), INFOS, settings())
    assert result.rebalances == 1
    assert [d.triggered for d in result.decisions] == [True, True, False, False]
    assert result.final_value == D("1150.18")
    assert result.hold_value == D("1148.99")
    assert result.pnl == D("150.18")
    assert result.pnl_vs_hold == D("1.19")
    assert len(result.fills) == 3 + 3  # the initial three buys, then sell BTC, buy ETH, buy BNB


def test_time_trigger_decides_only_at_the_interval() -> None:
    # Every 2 wakes: decisions at t0 and t2. At t2 the drift is the same as at t1, so the trades
    # and the final value (1,150.18) are the same, but no decision happens at t1.
    result = simulate(path(PATH), INFOS, settings(every=2))
    assert [d.time for d in result.decisions] == [T0, T0 + 2 * HOUR]
    assert result.final_value == D("1150.18")


def test_time_trigger_ignores_a_spike_that_reverts_between_decisions() -> None:
    # BTC spikes at t1 and is back at 20,000 at t2. The threshold trigger (every wake) sells at
    # t1, then at t2 holds 0.02387 BTC = 477.4 of 1,002.26 (47.63%, drift -2.37 < -2): it buys
    # back, 2 rebalances. The time trigger (every 2) looks at t2 only: no trade has happened, so
    # BTC 0.025 = 500 of 1,000 and BNB drift -1.01 is below 2: no order.
    spike = [("20000", "1000", "300"), ("22000", "1000", "300"), ("20000", "1000", "300")]
    time_result = simulate(path(spike), INFOS, settings(every=2))
    threshold_result = simulate(path(spike), INFOS, settings(every=1))
    assert time_result.rebalances == 0
    assert len(time_result.fills) == 3
    assert threshold_result.rebalances == 2
    assert len(threshold_result.fills) > 6


def test_hold_value_is_the_initial_allocation_held_to_the_last_close() -> None:
    assert hold_value(path(PATH), INFOS, settings()) == D("1148.99")


def test_align_keeps_only_times_every_symbol_has() -> None:
    series = path(PATH[:3])
    series["ETHUSDT"] = series["ETHUSDT"][:2]
    assert [row.time for row in align(series)] == [T0, T0 + HOUR]


def test_no_candles_is_refused() -> None:
    with pytest.raises(ValueError):
        simulate({}, INFOS, settings())


def test_taker_fee_is_taken_from_the_base_bought() -> None:
    # Taker 0.1%: a buy of 0.025 BTC holds 0.025 - 0.000025 = 0.024975 (fee in base).
    result = simulate(path(PATH[:1]), INFOS, replace(settings(), fees=FeeSchedule()))
    btc_fill = next(f for f in result.fills if f.symbol == "BTCUSDT")
    assert btc_fill.qty == D("0.025")
    assert btc_fill.commission == D("0.000025")
    assert btc_fill.commission_asset == "BTC"
