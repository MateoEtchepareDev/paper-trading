"""F26 B tester: TWAP and VP algo orders and the Futures Grid, checked against hand numbers.

Every expected number is worked out in a comment. The product code was not read as a source of
truth: the expected values come from the spec (docs/specs/F26-orders-and-bots-phase2.md, Phase B)
and from the arithmetic below. Market: BTCUSDT (minQty 0.00001, step 0.00001, tick 0.01).

Algo state tests drive AlgoState by hand: each minute the test asks for the child, fills it (or
not) and reports the children with observe(). Engine tests use the backtest engine with bars at
open 100. The Futures Grid tests use the real bot source through run_futures_bot (see
f26_b2_support.py for the matcher rules: a market order fills at the next open, a limit buy fills
when a later low is strictly below its price, a limit sell when a later high is strictly above).
"""

from collections.abc import Mapping
from decimal import Decimal

import pytest
from domain.fixtures import BTCUSDT

from application.f26_b2_support import (
    base_params,
    futures_fills,
    futures_open,
    net_position,
    path,
    run_futures_bot,
)
from papertrading.bots.futures_grid import futures_grid_preview
from papertrading.bots.params import FUTURES_GRID, validate_bot_params
from papertrading.domain.algo import (
    AlgoKind,
    AlgoRequest,
    AlgoState,
    AlgoStatus,
    Market,
    Urgency,
    check_request,
    slot_count,
    state_from_dict,
)
from papertrading.domain.engine.settings import BacktestSettings
from papertrading.domain.engine.step import Engine
from papertrading.domain.errors import DomainError, ErrorCode
from papertrading.domain.exchange.brackets import load_bracket_book
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.futures import (
    FuturesPosition,
    MarginMode,
    PositionSide,
    liquidation_price,
)
from papertrading.domain.models import (
    Candle,
    Order,
    OrderRequest,
    OrderSource,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
)

D = Decimal
SYMBOL = "BTCUSDT"
SYMBOLS = {SYMBOL: BTCUSDT}
MIN = 60_000
T0 = 1_000_000 * MIN


# --- Helpers ----------------------------------------------------------------------------------


def request(
    kind: AlgoKind,
    quantity: str,
    duration: int,
    *,
    futures: bool = False,
    urgency: Urgency | None = None,
    limit: str | None = None,
) -> AlgoRequest:
    return AlgoRequest(
        symbol=SYMBOL,
        side=Side.BUY,
        kind=kind,
        quantity=D(quantity),
        duration_s=duration,
        futures=futures,
        urgency=urgency,
        limit_price=None if limit is None else D(limit),
    )


def market(volume: str = "0", bid: str = "99", ask: str = "101") -> Market:
    return Market(bid=D(bid), ask=D(ask), minute_volume=D(volume), info=BTCUSDT)


def child(
    order_id: int, qty: str, executed: str, price: str, status: OrderStatus | None = None
) -> Order:
    """A child order with `executed` of `qty` filled. Without a status it is FILLED when complete
    and EXPIRED otherwise (an IOC child that did not trade)."""
    done, total = D(executed), D(qty)
    if status is None:
        status = OrderStatus.FILLED if done == total else OrderStatus.EXPIRED
    return Order(
        order_id=order_id,
        client_order_id=f"algo-{order_id}",
        symbol=SYMBOL,
        side=Side.BUY,
        type=OrderType.LIMIT,
        time_in_force=TimeInForce.IOC,
        orig_qty=total,
        orig_quote_order_qty=None,
        price=D(price),
        stop_price=None,
        trailing_delta=None,
        status=status,
        executed_qty=done,
        cummulative_quote_qty=done * D(price),
        time=0,
        update_time=0,
        source=OrderSource.ALGO,
        source_id="1",
    )


def refusal(req: AlgoRequest, reference: str = "100", open_count: int = 0) -> DomainError:
    with pytest.raises(DomainError) as caught:
        check_request(req, BTCUSDT, D(reference), open_count)
    return caught.value


# --- 1. TWAP: duration boundaries, minQty, futures notional, limit, cancel, money ------------


def test_slice_count_at_the_duration_boundaries() -> None:
    # Slots are minutes, rounded up: 300 s = 5 slots, 86,400 s = 1,440 slots.
    assert slot_count(300) == 5
    assert slot_count(86_400) == 1_440
    # 300 and 86,400 s are allowed; 299 s and 86,401 s are refused with the duration limit.
    check_request(request(AlgoKind.TWAP, "0.5", 300), BTCUSDT, D("100"), 0)
    check_request(request(AlgoKind.TWAP, "0.5", 86_400), BTCUSDT, D("100"), 0)
    for duration in (299, 86_401):
        error = refusal(request(AlgoKind.TWAP, "0.5", duration))
        assert error.info.code == ErrorCode.ALGO_LIMIT
        assert "300 to 86400" in (error.info.hint or "")


def test_a_300_second_twap_sends_5_slices_of_0_2() -> None:
    # 1 BTC over 300 s: slot k (minutes 0..4) sends 1 x k / 5 less what filled = 0.2 each, since
    # each one fills. After the fifth fill the order is FINISHED, so minute 5 sends nothing.
    state = AlgoState(1, "person", request(AlgoKind.TWAP, "1", 300), 0)
    orders: list[Order] = []
    sent: list[Decimal] = []
    for minute in range(6):
        req = state.next_child(minute * MIN, market(), has_open=False)
        if req is not None:
            qty = D(str(req.quantity))
            sent.append(qty)
            orders.append(child(len(orders) + 1, str(qty), str(qty), "100"))
            state.observe(orders)
    assert sent == [D("0.2")] * 5
    assert state.status is AlgoStatus.FINISHED
    assert state.executed == D("1")


def test_a_86400_second_twap_sends_1440_slices_of_0_001() -> None:
    # 1.44 BTC over 86,400 s: 1,440 slots of 1.44 / 1,440 = 0.001 each, one a minute from minute 0
    # to minute 1,439. Each one fills, so the order is FINISHED after the last one and sends
    # nothing at the end.
    state = AlgoState(1, "person", request(AlgoKind.TWAP, "1.44", 86_400), 0)
    orders: list[Order] = []
    for minute in range(1_440):
        req = state.next_child(minute * MIN, market(), has_open=False)
        assert req is not None and req.quantity == D("0.001"), minute
        orders.append(child(len(orders) + 1, "0.001", "0.001", "100"))
        state.observe(orders)
    assert len(orders) == 1_440
    assert state.status is AlgoStatus.FINISHED
    assert state.executed == D("1.44")
    assert state.next_child(1_440 * MIN, market(), has_open=False) is None


def test_quantity_per_minute_exactly_at_min_qty_is_refused() -> None:
    # minQty 0.00001. 0.00005 x 60 / 300 = 0.00001 exactly, which is equal to minQty: refused,
    # because the rule is "greater than". 0.00006 x 60 / 300 = 0.000012: accepted.
    error = refusal(request(AlgoKind.TWAP, "0.00005", 300), reference="100")
    assert error.info.code == ErrorCode.ALGO_LIMIT
    assert "above 0.00001" in (error.info.hint or "")
    check_request(request(AlgoKind.TWAP, "0.00006", 300), BTCUSDT, D("100"), 0)


def test_futures_twap_notional_exactly_1000_is_refused() -> None:
    # 10 BTC x 100 = 1,000 exactly: refused, because the rule is "more than 1,000 USDT".
    # 10.00001 x 100 = 1,000.001: accepted. The per-minute rule is fine: 10 x 60 / 600 = 1 > minQty.
    error = refusal(request(AlgoKind.TWAP, "10", 600, futures=True), reference="100")
    assert error.info.code == ErrorCode.ALGO_LIMIT
    assert "above 1,000" in (error.info.hint or "")
    check_request(request(AlgoKind.TWAP, "10.00001", 600, futures=True), BTCUSDT, D("100"), 0)


def test_a_limit_price_blocks_slices_then_they_resume() -> None:
    # 1 BTC over 600 s with a buy limit at 100. Slot k targets 1 x k / 10 less what filled.
    # Minutes 0 to 2: the ask is 101, so each IOC child expires unfilled and the target grows:
    # 0.1, 0.2, 0.3. Minute 3 (target 0.4) and minute 4 (target 0.5 less 0.4 = 0.1) fill at 100.
    # Sent: 0.1, 0.2, 0.3, 0.4, 0.1. Executed 0.5 at 100, average 100, still WORKING.
    state = AlgoState(1, "person", request(AlgoKind.TWAP, "1", 600, limit="100"), 0)
    orders: list[Order] = []
    sent: list[Decimal] = []
    for minute, ask in enumerate(["101", "101", "101", "100", "100"]):
        req = state.next_child(minute * MIN, market(ask=ask), has_open=False)
        assert req is not None
        assert req.type is OrderType.LIMIT and req.price == D("100")
        assert req.time_in_force is TimeInForce.IOC
        qty = D(str(req.quantity))
        sent.append(qty)
        filled = qty if D(ask) <= D("100") else D("0")
        orders.append(child(len(orders) + 1, str(qty), str(filled), "100"))
        state.observe(orders)
    assert sent == [D("0.1"), D("0.2"), D("0.3"), D("0.4"), D("0.1")]
    assert state.executed == D("0.5")
    assert state.average_price == D("100")
    assert state.status is AlgoStatus.WORKING


def test_cancel_mid_run_keeps_the_executed_quantity_and_average_price() -> None:
    # Slot 1 (0.1 at 100) and slot 2 (0.1 at 102) fill: quote 10 + 10.2 = 20.2 over 0.2 BTC, so
    # the average is 101. Slot 3 (0.1) is open at minute 2 and is cancelled there.
    state = AlgoState(1, "person", request(AlgoKind.TWAP, "1", 600), 0)
    orders: list[Order] = []
    assert state.next_child(0, market(), has_open=False) is not None
    orders.append(child(1, "0.1", "0.1", "100"))
    state.observe(orders)
    assert state.next_child(MIN, market(), has_open=False) is not None
    orders.append(child(2, "0.1", "0.1", "102"))
    state.observe(orders)
    assert state.next_child(2 * MIN, market(), has_open=False) is not None
    orders.append(child(3, "0.1", "0", "100", OrderStatus.NEW))
    state.observe(orders)
    assert state.executed == D("0.2")

    assert state.cancel() is True
    orders[2] = child(3, "0.1", "0", "100", OrderStatus.CANCELED)  # the driver cancels it
    state.observe(orders)
    assert state.status is AlgoStatus.CANCELLED
    assert state.executed == D("0.2")
    assert state.quote == D("20.2")
    assert state.average_price == D("101")
    assert state.next_child(3 * MIN, market(), has_open=False) is None
    assert state.cancel() is False


def _engine(fees: FeeSchedule, usdt: str) -> Engine:
    settings = BacktestSettings(
        symbol=SYMBOL,
        initial_balances={"USDT": D(usdt), "BTC": D("0")},
        fees=fees,
        slippage_bps=D("0"),
    )
    return Engine(settings, SYMBOLS)


def _bars(count: int) -> list[Candle]:
    return [
        Candle(t=T0 + i * MIN, o=100.0, h=100.0, l=100.0, c=100.0, v=1000.0)
        for i in range(count)
    ]


def test_money_reconciles_fees_wallet_and_locked_funds() -> None:
    # Spot TWAP 0.5 BTC over 600 s, taker fee 0.1%, price 100 for every candle. Ten market buys of
    # 0.05 BTC fill at the next open (100 each). The fee on a buy is taken in the BTC received:
    # 0.05 x 0.001 = 0.00005 a slice, 0.0005 in all. So:
    #   BTC free   = 0.5 - 0.0005 = 0.4995 (nothing locked, the market children lock nothing)
    #   USDT free  = 10,000,000 - 0.5 x 100 = 9,999,950 (the fee is not taken in USDT)
    #   fee in USDT terms = 0.0005 x 100 = 0.05
    engine = _engine(FeeSchedule(maker=D("0.001"), taker=D("0.001")), "10000000")
    bars = _bars(12)
    intent = {"algo": {"kind": "TWAP", "side": "BUY", "quantity": "0.5", "duration_s": 600}}
    for index, bar in enumerate(bars):
        engine.process(bar)
        if index == 0:
            engine.submit([intent], bar)
    algo = engine.algos.states[0]
    assert algo.status is AlgoStatus.FINISHED
    assert algo.executed == D("0.5")
    assert algo.average_price == D("100")
    btc = engine.wallet.balance("BTC")
    usdt = engine.wallet.balance("USDT")
    assert btc.free == D("0.4995")
    assert btc.locked == D("0")
    assert usdt.free == D("9999950")
    assert usdt.locked == D("0")
    # Reconciliation: the spent USDT and the received BTC less the fee equal what was filled.
    assert D("10000000") - usdt.free == algo.quote
    assert btc.free + btc.locked == algo.executed - D("0.0005")


# --- 2. VP: participation, zero volume, open limits ------------------------------------------


def _run_vp(urgency: Urgency, volumes: Mapping[int, str]) -> list[OrderRequest]:
    """A 1,000 BTC VP over 1,200 s, every child filled at 100. `volumes[m]` is the volume of the
    minute that ends at minute m (the market's minute volume at that tick). Minute 0 sends
    nothing."""
    state = AlgoState(1, "person", request(AlgoKind.VP, "1000", 1_200, urgency=urgency), 0)
    orders: list[Order] = []
    sent: list[OrderRequest] = []
    for minute in range(4):
        volume = volumes.get(minute, "0")
        req = state.next_child(minute * MIN, market(volume), has_open=False)
        if req is not None:
            sent.append(req)
            orders.append(child(len(orders) + 1, str(req.quantity), str(req.quantity), "100"))
            state.observe(orders)
    return sent


def test_vp_participation_per_urgency_from_scripted_volume() -> None:
    # Scripted volume: 1,000 BTC in the first minute, 0 in the second, 4,000 in the third.
    # Minute 1 sends the share of 1,000: LOW 5% = 50, MEDIUM 10% = 100, HIGH 20% = 200.
    # Minute 2 has no volume, so it sends nothing and its slot is passed.
    # Minute 3 sends the share of 4,000: LOW 200, MEDIUM 400, HIGH 800. The remaining quantity
    # (950, 900 and 800) is at least each share, so no slice is capped.
    # Prices: LOW rests at the bid 99, MEDIUM at the mid 100, HIGH at the ask 101.
    volumes = {1: "1000", 2: "0", 3: "4000"}
    expected = {
        Urgency.LOW: (["50", "200"], "99"),
        Urgency.MEDIUM: (["100", "400"], "100"),
        Urgency.HIGH: (["200", "800"], "101"),
    }
    for urgency, (quantities, price) in expected.items():
        sent = _run_vp(urgency, volumes)
        assert [r.quantity for r in sent] == [D(q) for q in quantities], urgency
        assert {str(r.price) for r in sent} == {price}, urgency
        assert all(r.type is OrderType.LIMIT and r.time_in_force is TimeInForce.IOC for r in sent)


def test_vp_with_zero_volume_sends_nothing_and_expires() -> None:
    # No trades in any minute: every slot's share is 0, so nothing is sent. At 1,200 s the rest
    # expires with 0 executed.
    state = AlgoState(1, "person", request(AlgoKind.VP, "1000", 1_200, urgency=Urgency.LOW), 0)
    for minute in range(1, 21):
        assert state.next_child(minute * MIN, market("0"), has_open=False) is None
    state.settle(1_200 * 1_000, has_open=False)
    assert state.children == []
    assert state.executed == D("0")
    assert state.status is AlgoStatus.EXPIRED


def test_open_order_limits_are_10_for_futures_vp_and_20_for_spot_vp() -> None:
    # Futures VP: 1,000 x 100 = 100,000 notional (above 10,000). 9 open is fine; 10 is the limit.
    futures_vp = request(AlgoKind.VP, "1000", 1_200, futures=True, urgency=Urgency.LOW)
    check_request(futures_vp, BTCUSDT, D("100"), 9)
    error = refusal(futures_vp, open_count=10)
    assert error.info.code == ErrorCode.ALGO_LIMIT
    assert "VP allows 10 open" in (error.info.hint or "")
    # Spot VP: 1,000 x 100 = 100,000 (at least 1,000). 19 open is fine; 20 is the limit.
    spot_vp = request(AlgoKind.VP, "1000", 1_200, urgency=Urgency.LOW)
    check_request(spot_vp, BTCUSDT, D("100"), 19)
    error = refusal(spot_vp, open_count=20)
    assert error.info.code == ErrorCode.ALGO_LIMIT
    assert "VP allows 20 open" in (error.info.hint or "")


# --- 3. Restart mid-TWAP ---------------------------------------------------------------------


def test_restart_mid_twap_sends_no_slice_twice_and_keeps_the_executed_quantity() -> None:
    # 0.5 BTC over 600 s: slots of 0.05. Slots 1 and 2 fill (executed 0.1). Slot 3 (0.05) is sent
    # at minute 2 and is still open when the process restarts at 2 min 30 s.
    state = AlgoState(1, "person", request(AlgoKind.TWAP, "0.5", 600), 0)
    orders: list[Order] = []
    for minute in range(2):
        req = state.next_child(minute * MIN, market(), has_open=False)
        assert req is not None and req.quantity == D("0.05")
        orders.append(child(len(orders) + 1, "0.05", "0.05", "100"))
        state.observe(orders)
    req3 = state.next_child(2 * MIN, market(), has_open=False)
    assert req3 is not None and req3.quantity == D("0.05")
    orders.append(child(3, "0.05", "0", "100", OrderStatus.NEW))
    state.observe(orders)

    restored = state_from_dict(state.to_dict())
    assert restored.executed == D("0.1")
    assert restored.next_slot == 4
    # At 2 min 30 s: slot 3 is still open, and slot 3 is already decided: nothing goes out.
    assert restored.next_child(150_000, market(), has_open=True) is None
    assert restored.next_child(150_000, market(), has_open=False) is None

    # Slot 3 fills at 3 min. Slot 4 targets 0.5 x 4 / 10 = 0.2, less 0.15 filled: 0.05, sent once.
    orders[2] = child(3, "0.05", "0.05", "100")
    restored.observe(orders)
    assert restored.executed == D("0.15")
    req4 = restored.next_child(3 * MIN, market(), has_open=False)
    assert req4 is not None and req4.quantity == D("0.05")
    orders.append(child(4, "0.05", "0.05", "100"))
    restored.observe(orders)
    assert restored.next_child(3 * MIN, market(), has_open=False) is None
    assert len(orders) == 4  # four children in all, each sent once
    assert restored.executed == D("0.2")


# --- 4. Futures Grid -------------------------------------------------------------------------


async def test_a_neutral_grids_first_trade_opens_a_short_above_the_price() -> None:
    # Start at 140 flat. The grid's orders: BUY 4 at 100, SELL 4 at 150, SELL 3 at 200.
    # Candle 1 high 151 fills the SELL 4 at 150 first: a short of 4 above the price.
    # The answer (a BUY at 100) is the BUY already resting there, so nothing new is sent.
    candles = path([(140, 140, 140, 140), (140, 151, 140, 151)])
    engine, _ = await run_futures_bot(base_params(), candles)
    assert futures_fills(engine) == [("SELL", 150.0, 4.0)]
    assert net_position(engine) == -4.0
    assert sorted(futures_open(engine)) == [
        ("BUY", 100.0, 4.0, False),
        ("SELL", 200.0, 3.0, False),
    ]


async def test_a_neutral_grids_later_trade_opens_a_long_below_the_price() -> None:
    # Continue: candle 2 low 99 fills the BUY 4 at 100. That closes the short (net 0), and it
    # answers with a SELL 4 at 150 (opened = False, so not reduce-only). The 200 sell is still open.
    candles = path(
        [(140, 140, 140, 140), (140, 151, 140, 151), (140, 140, 99, 100), (100, 100, 100, 100)]
    )
    engine, _ = await run_futures_bot(base_params(), candles)
    assert futures_fills(engine) == [("SELL", 150.0, 4.0), ("BUY", 100.0, 4.0)]
    assert net_position(engine) == 0.0
    assert sorted(futures_open(engine)) == [
        ("SELL", 150.0, 4.0, False),
        ("SELL", 200.0, 3.0, False),
    ]


async def test_long_mode_initial_position_is_the_sum_of_the_sells_above() -> None:
    # Start at 120: the levels above are 150 (pair 0 quantity 4) and 200 (pair 1 quantity 3).
    # Market buy 4 + 3 = 7 BTC at the next open, 120. Position +7.
    # Preview: margin 1,800 / 3 = 600 per level; initial margin 7 x 120 / 1 = 840.
    candles = path([(120, 120, 120, 120), (120, 121, 119, 120), (120, 121, 119, 120)])
    engine, _ = await run_futures_bot(base_params(direction="long"), candles)
    assert futures_fills(engine) == [("BUY", 120.0, 7.0)]
    assert net_position(engine) == 7.0
    assert sorted(futures_open(engine)) == [
        ("BUY", 100.0, 4.0, False),
        ("SELL", 150.0, 4.0, True),
        ("SELL", 200.0, 3.0, True),
    ]
    preview = futures_grid_preview(base_params(direction="long"), D("120"))
    assert preview.initial_position == D("7")
    assert preview.initial_margin == D("840")
    assert preview.margin_per_level == D("600")


def test_investment_margin_and_liquidation_price_by_hand() -> None:
    # Investment 1,800 at 5x over 2 grids: notional per level 1,800 x 5 / 3 = 3,000, margin per
    # level 3,000 / 5 = 600. Pair quantities: 3,000 / 150 = 20 and 3,000 / 200 = 15.
    # Long at 120: the sells above are 20 + 15 = 35 BTC, so the initial margin is
    # 35 x 120 / 5 = 840.
    # Liquidation (isolated long, MMR 0.4%, no cum): LP = (M - q x E) / (q x (mmr - 1))
    #   = (840 - 35 x 120) / (35 x (0.004 - 1)) = (-3,360) / (-34.86) = 96.38554.
    raw = base_params(direction="long", leverage=5)
    preview = futures_grid_preview(raw, D("120"))
    assert preview.notional_per_level == D("3000")
    assert preview.margin_per_level == D("600")
    assert preview.initial_position == D("35")
    assert preview.initial_margin == D("840")

    # One symbol table: 4,200 notional sits in the 0.4% tier with no cum.
    table = load_bracket_book(
        {
            "version": "tester",
            "generic": {
                "approximate": True,
                "brackets": [
                    {"floor": "0", "cap": None, "max_leverage": 125, "mmr": "0.004", "cum": "0"}
                ],
            },
            "symbols": {
                SYMBOL: {
                    "approximate": True,
                    "brackets": [
                        {"floor": "0", "cap": None, "max_leverage": 125, "mmr": "0.004", "cum": "0"}
                    ],
                }
            },
        }
    ).table_for(SYMBOL)
    leg = FuturesPosition(SYMBOL, PositionSide.LONG, D("35"), D("120"), isolated_margin=D("840"))
    lp = liquidation_price(table, [leg], D("840"), MarginMode.ISOLATED)
    assert lp is not None
    assert abs(float(lp) - 96.38554) < 0.0001
    assert validate_bot_params(FUTURES_GRID, raw)["leverage"] == 5


async def test_a_backtest_liquidation_stops_the_bot_and_closes_the_leg() -> None:
    # Leverage 20: the BUY 80 at 100 (pair 0 at 12,000 notional) has an isolated margin of
    # 80 x 100 / 20 = 400. Its liquidation price is (400 - 8,000) / (80 x (0.004 - 1)) = 95.3815.
    # Candle 1 fills the BUY (low 99). Candle 2 has a mark of 94, below 95.38: liquidated, and the
    # run ends at that candle. Nothing is sent after it.
    candles = path(
        [
            (140, 140, 140, 140),
            (140, 140, 99, 100),
            (100, 100, 94, 94),
            (94, 140, 94, 140),
            (140, 140, 140, 140),
        ]
    )
    engine, _ = await run_futures_bot(base_params(leverage=20), candles)
    assert engine.futures_account is not None
    assert len(engine.futures_account.liquidations) == 1
    assert futures_fills(engine) == [("BUY", 100.0, 80.0)]
    assert net_position(engine) == 0.0
    assert futures_open(engine) == []


async def test_an_upper_stop_price_ends_the_bot_and_cancels_its_orders() -> None:
    # Range 100 to 200, upper stop 210 (stops must sit outside the range). Candle 1 fills the
    # BUY 4 at 100 and rests the SELL 4 at 150. Candle 2 has a high of 215: it fills the SELL 4 at
    # 150 and the SELL 3 at 200 (both crossed). The answer to the 150 sell is a BUY at 100, which
    # is already resting, so nothing new is placed. The high is at or above 210, so the bot stops:
    # it cancels what is open (nothing). Net short 3 (keep). Candle 3 is back inside: nothing sent.
    candles = path(
        [
            (140, 140, 140, 140),
            (140, 140, 99, 100),
            (140, 215, 140, 215),
            (215, 215, 120, 120),
        ]
    )
    engine, _ = await run_futures_bot(base_params(upper_stop_price=210), candles)
    assert sorted(futures_fills(engine)) == sorted(
        [("BUY", 100.0, 4.0), ("SELL", 150.0, 4.0), ("SELL", 200.0, 3.0)]
    )
    assert net_position(engine) == -3.0
    assert futures_open(engine) == []


async def test_a_lower_stop_with_on_stop_keep_leaves_the_position_open() -> None:
    # Long from 120: 7 BTC bought at 120 (candle 1 open). Lower stop 95 (below the range). Candle 2
    # has a low of 94: it crosses the stop and also the resting BUY 4 at 100 (fills at 100). The
    # bot cancels what is open and keeps the position: 7 + 4 = 11 BTC (on_stop keep).
    candles = path(
        [
            (120, 120, 120, 120),
            (120, 121, 119, 120),
            (120, 121, 94, 96),
            (104, 104, 104, 104),
        ]
    )
    engine, _ = await run_futures_bot(
        base_params(direction="long", lower_stop_price=95, on_stop="keep"), candles
    )
    assert futures_fills(engine) == [("BUY", 120.0, 7.0), ("BUY", 100.0, 4.0)]
    assert net_position(engine) == 11.0
    assert futures_open(engine) == []


async def test_a_lower_stop_with_on_stop_close_sells_the_position_at_the_next_open() -> None:
    # Same path as the keep test. With on_stop close, a reduce-only market sell of 11 (7 + 4) is
    # sent at candle 2 and fills at candle 3's open, 104. Position 0.
    # Realised P&L of the close, before fees: 7 x (104 - 120) + 4 x (104 - 100) = -112 + 16 = -96.
    candles = path(
        [
            (120, 120, 120, 120),
            (120, 121, 119, 120),
            (120, 121, 94, 96),
            (104, 104, 104, 104),
        ]
    )
    engine, _ = await run_futures_bot(
        base_params(direction="long", lower_stop_price=95, on_stop="close"), candles
    )
    assert futures_fills(engine) == [
        ("BUY", 120.0, 7.0),
        ("BUY", 100.0, 4.0),
        ("SELL", 104.0, 11.0),
    ]
    assert net_position(engine) == 0.0
    assert futures_open(engine) == []

