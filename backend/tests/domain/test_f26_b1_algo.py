"""F26 B1: TWAP and VP algo orders. The rules and the slices by hand, then the backtest engine.

Hand numbers (BTCUSDT: lot step and minQty 0.00001; fees and slippage zero in the engine runs):
- TWAP 0.5 BTC over 600 s is 10 slots of 60 s (slots at 0, 60, ... 540 s). Slot k sends
  0.5 x k / 10 less what filled, so each slot sends 0.05 when the last one filled.
- VP: the share of the last minute's volume (LOW 5%, MEDIUM 10%, HIGH 20%). With 1,000 BTC traded
  in the minute, the slice is 50, 100 and 200 BTC.
- Spot limits: quantity x 60 / duration must be above minQty; the duration is 300 to 86,400 s.
- Notional: futures TWAP above 1,000 USDT (at most 50 M on BTCUSDT); futures VP above 10,000 USDT;
  spot VP at least 1,000 USDT.
- Open counts: futures TWAP 30, futures VP 10, spot TWAP 20, spot VP 20.
"""

from collections.abc import Mapping, Sequence
from decimal import Decimal

import pytest

from papertrading.domain.algo import (
    AlgoKind,
    AlgoRequest,
    AlgoState,
    AlgoStatus,
    Market,
    Urgency,
    check_request,
    request_from_mapping,
    state_from_dict,
)
from papertrading.domain.engine.settings import BacktestSettings, FuturesRun
from papertrading.domain.engine.step import Engine
from papertrading.domain.errors import DomainError, ErrorCode
from papertrading.domain.exchange.brackets import load_bracket_book
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.futures import MarginMode, PositionMode
from papertrading.domain.models import (
    Candle,
    Order,
    OrderSource,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
)

from .fixtures import BTCUSDT

D = Decimal
SYMBOL = "BTCUSDT"
SYMBOLS = {SYMBOL: BTCUSDT}
MIN = 60_000
T0 = 1_000_000 * MIN


def twap(quantity: str = "0.5", duration: int = 600, **extra: object) -> AlgoRequest:
    return AlgoRequest(
        symbol=SYMBOL,
        side=Side.BUY,
        kind=AlgoKind.TWAP,
        quantity=D(quantity),
        duration_s=duration,
        **extra,  # type: ignore[arg-type]
    )


def vp(urgency: Urgency = Urgency.LOW, quantity: str = "1000", **extra: object) -> AlgoRequest:
    return AlgoRequest(
        symbol=SYMBOL,
        side=Side.BUY,
        kind=AlgoKind.VP,
        quantity=D(quantity),
        duration_s=1200,
        urgency=urgency,
        **extra,  # type: ignore[arg-type]
    )


def market(minute_volume: str = "0", bid: str | None = "99", ask: str | None = "101") -> Market:
    return Market(
        bid=None if bid is None else D(bid),
        ask=None if ask is None else D(ask),
        minute_volume=D(minute_volume),
        info=BTCUSDT,
    )


def order(order_id: int, qty: str, filled: str, price: str = "100") -> Order:
    """A child order that filled `filled` of `qty` (IOC children end expired or filled)."""
    done = D(filled)
    status = OrderStatus.FILLED if done == D(qty) else OrderStatus.EXPIRED
    return Order(
        order_id=order_id,
        client_order_id=f"algo-{order_id}",
        symbol=SYMBOL,
        side=Side.BUY,
        type=OrderType.LIMIT,
        time_in_force=TimeInForce.IOC,
        orig_qty=D(qty),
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


def state(request: AlgoRequest, start: int = 0) -> AlgoState:
    return AlgoState(1, "person", request, start)


# --- Limits -----------------------------------------------------------------------------------


def _refused(request: AlgoRequest, reference: str = "100", open_count: int = 0) -> str:
    with pytest.raises(DomainError) as caught:
        check_request(request, BTCUSDT, D(reference), open_count)
    return caught.value.info.hint or caught.value.info.message


def test_duration_must_be_5_minutes_to_1_day() -> None:
    # 299 s is refused and 300 s is allowed; 86,400 s is allowed and 86,401 s is refused.
    assert "300 to 86400" in _refused(twap(duration=299), "100", 0)
    check_request(twap(duration=300), BTCUSDT, D("100"), 0)
    check_request(twap(duration=86_400), BTCUSDT, D("100"), 0)
    assert "300 to 86400" in _refused(twap(duration=86_401))


def test_minimum_quantity_per_minute_is_strict() -> None:
    # 0.0001 x 60 / 600 = 0.00001, which is equal to minQty: refused. 0.0002 gives 0.00002: fine.
    assert "above 0.00001" in _refused(twap(quantity="0.0001", duration=600))
    check_request(twap(quantity="0.0002", duration=600), BTCUSDT, D("100"), 0)


def test_spot_vp_needs_at_least_1000_usdt_and_no_price() -> None:
    # 10 x 100 = 1,000 is enough; 9.99 x 100 = 999 is not.
    check_request(vp(quantity="10"), BTCUSDT, D("100"), 0)
    assert "at least 1,000" in _refused(vp(quantity="9.99"), "100")
    with pytest.raises(DomainError) as caught:
        check_request(vp(quantity="10", limit_price=D("100")), BTCUSDT, D("100"), 0)
    assert caught.value.info.location == "limitPrice"


def test_futures_twap_notional_is_above_1000_and_below_the_symbol_maximum() -> None:
    # 10 x 100 = 1,000 is refused ("above"); 10.01 x 100 = 1,001 is fine.
    futures = twap(quantity="10", futures=True)
    assert "above 1,000" in _refused(futures, "100")
    check_request(twap(quantity="10.01", futures=True), BTCUSDT, D("100"), 0)
    # 5,001 x 10,000 = 50,010,000 is above 50 M on BTCUSDT.
    assert "maximum" in _refused(twap(quantity="5001", futures=True), "10000")


def test_futures_vp_notional_is_above_10000() -> None:
    # 100 x 100 = 10,000 is refused; 100.01 x 100 = 10,001 is fine.
    assert "10,000" in _refused(vp(quantity="100", futures=True), "100")
    check_request(vp(quantity="100.01", futures=True), BTCUSDT, D("100"), 0)


def test_open_counts_per_market_and_kind() -> None:
    # Spot TWAP allows 20 open: 20 open is refused, 19 is fine. Futures VP allows 10.
    _refused(twap(), "100", 20)
    check_request(twap(), BTCUSDT, D("100"), 19)
    assert "allows 10" in _refused(vp(quantity="101", futures=True), "100", 10)


def test_reduce_only_is_futures_only_and_not_in_hedge_mode() -> None:
    with pytest.raises(DomainError):
        check_request(twap(reduce_only=True), BTCUSDT, D("100"), 0)
    hedge = twap(futures=True, reduce_only=True, position_side="LONG")
    with pytest.raises(DomainError):
        check_request(hedge, BTCUSDT, D("100"), 0)


def test_vp_needs_urgency_and_twap_must_not_have_one() -> None:
    with pytest.raises(DomainError):
        check_request(
            AlgoRequest(SYMBOL, Side.BUY, AlgoKind.VP, D("1000"), 600), BTCUSDT, D("100"), 0
        )
    with pytest.raises(DomainError):
        check_request(twap(urgency=Urgency.LOW), BTCUSDT, D("100"), 0)


def test_lot_size_refusals_carry_the_limit_code() -> None:
    with pytest.raises(DomainError) as caught:
        check_request(twap(quantity="0.000001"), BTCUSDT, D("100"), 0)
    assert caught.value.info.code == ErrorCode.ALGO_LIMIT


def test_request_from_mapping_reads_the_intent() -> None:
    req = request_from_mapping(
        {"kind": "vp", "side": "sell", "quantity": "2", "duration_s": 900, "urgency": "high"},
        SYMBOL,
        futures=True,
    )
    assert req == AlgoRequest(
        SYMBOL, Side.SELL, AlgoKind.VP, D("2"), 900, futures=True, urgency=Urgency.HIGH
    )


# --- TWAP slices ------------------------------------------------------------------------------


def test_twap_sends_0_05_each_minute_as_the_fills_come_in() -> None:
    # 0.5 over 600 s: slot k at k-1 minutes sends 0.5 x k / 10 less what filled, so 0.05 per slot.
    algo = state(twap())
    sent: list[str] = []
    filled: list[Order] = []
    for slot in range(10):
        req = algo.next_child(slot * MIN, market(), has_open=False)
        assert req is not None
        sent.append(str(req.quantity))
        algo.children.append(slot + 1)
        filled.append(order(slot + 1, str(req.quantity), str(req.quantity)))
        algo.observe(filled)
    assert sent == ["0.05"] * 10
    assert algo.status is AlgoStatus.FINISHED
    assert algo.executed == D("0.5")


def test_twap_child_is_a_market_order_without_a_limit_and_an_ioc_limit_with_one() -> None:
    market_child = state(twap()).next_child(0, market(), False)
    assert market_child is not None
    assert market_child.type is OrderType.MARKET
    assert market_child.time_in_force is None
    assert market_child.source is OrderSource.ALGO
    assert market_child.source_id == "1"

    limited = state(twap(limit_price=D("99"))).next_child(0, market(), False)
    assert limited is not None
    assert limited.type is OrderType.LIMIT
    assert limited.time_in_force is TimeInForce.IOC
    assert limited.price == D("99")


def test_unfilled_slice_carries_over_to_the_next_slot() -> None:
    # Slot 1 sends 0.05 and it does not fill: slot 2 sends 0.10 (0.10 - 0 filled).
    # Slot 2 fills 0.10: slot 3 sends 0.15 - 0.10 = 0.05.
    algo = state(twap(limit_price=D("99")))
    first = algo.next_child(0, market(), False)
    assert first is not None and first.quantity == D("0.05")
    algo.children.append(1)
    algo.observe([order(1, "0.05", "0")])
    second = algo.next_child(MIN, market(), False)
    assert second is not None and second.quantity == D("0.10")
    algo.children.append(2)
    algo.observe([order(2, "0.10", "0.10")])
    third = algo.next_child(2 * MIN, market(), False)
    assert third is not None and third.quantity == D("0.05")


def test_a_resting_child_blocks_the_next_slot_rather_than_doubling_it() -> None:
    algo = state(twap())
    assert algo.next_child(0, market(), has_open=True) is None
    # The slot was not decided, so the same slot goes out once nothing is open.
    assert algo.next_child(0, market(), has_open=False) is not None


def test_the_end_time_expires_what_is_left_once_nothing_is_open() -> None:
    # 0.5 over 600 s with nothing filled: at 600 s the order expires with 0 executed.
    algo = state(twap(limit_price=D("99")))
    algo.children.append(1)
    algo.observe([order(1, "0.05", "0.02")])
    algo.settle(599_999, has_open=False)
    assert algo.status is AlgoStatus.WORKING
    algo.settle(600_000, has_open=False)
    assert algo.status is AlgoStatus.EXPIRED
    assert algo.executed == D("0.02")
    assert algo.average_price == D("100")


def test_a_cancelled_order_keeps_its_executed_quantity() -> None:
    algo = state(twap())
    algo.children.append(1)
    algo.observe([order(1, "0.05", "0.05")])
    assert algo.cancel() is True
    assert algo.status is AlgoStatus.CANCELLED
    assert algo.executed == D("0.05")
    assert algo.cancel() is False


# --- VP slices --------------------------------------------------------------------------------


def test_vp_slice_is_its_share_of_the_last_minutes_volume() -> None:
    # 1,000 BTC traded in the last minute: LOW 5% = 50, MEDIUM 10% = 100, HIGH 20% = 200.
    sizes = {
        Urgency.LOW: "50",
        Urgency.MEDIUM: "100",
        Urgency.HIGH: "200",
    }
    for urgency, expected in sizes.items():
        algo = state(vp(urgency))
        assert algo.next_child(0, market("1000"), False) is None  # no minute yet
        req = algo.next_child(MIN, market("1000"), False)
        assert req is not None and req.quantity == D(expected)


def test_vp_prices_by_urgency_with_a_limit_cap() -> None:
    # Bid 99, ask 101, mid 100. A buy: LOW at 99, MEDIUM at 100, HIGH at 101.
    # A sell: LOW at 101, MEDIUM at 100, HIGH at 99. A buy LOW capped at 100 stays at 99.
    prices = {
        (Urgency.LOW, Side.BUY): "99",
        (Urgency.MEDIUM, Side.BUY): "100",
        (Urgency.HIGH, Side.BUY): "101",
        (Urgency.LOW, Side.SELL): "101",
        (Urgency.MEDIUM, Side.SELL): "100",
        (Urgency.HIGH, Side.SELL): "99",
    }
    for (urgency, side), expected in prices.items():
        req = AlgoRequest(SYMBOL, side, AlgoKind.VP, D("1000"), 1200, urgency=urgency)
        child = state(req).next_child(MIN, market("1000"), False)
        assert child is not None and child.price == D(expected)
        assert child.type is OrderType.LIMIT and child.time_in_force is TimeInForce.IOC
    capped = AlgoRequest(
        SYMBOL, Side.BUY, AlgoKind.VP, D("1000"), 1200, urgency=Urgency.HIGH, limit_price=D("100")
    )
    child = state(capped).next_child(MIN, market("1000"), False)
    assert child is not None and child.price == D("100")


def test_vp_skips_a_minute_without_volume_and_without_a_book() -> None:
    assert state(vp()).next_child(MIN, market("0"), False) is None
    assert state(vp()).next_child(MIN, market("1000", bid=None), False) is None


# --- Restart and state ------------------------------------------------------------------------


def test_restart_resumes_at_the_next_minute_and_keeps_the_executed_quantity() -> None:
    # Four slots filled 0.05 each (0.20). The process stops, and the saved state is loaded at
    # 4 min 30 s: the due slot 5 goes out for 0.25 - 0.20 = 0.05, once. The next slot is at 5 min.
    algo = state(twap())
    algo.children = [1, 2, 3, 4]
    algo.observe([order(i, "0.05", "0.05") for i in range(1, 5)])
    algo.next_slot = 5
    restored = state_from_dict(algo.to_dict())
    assert restored.executed == D("0.20")
    assert restored.children == [1, 2, 3, 4]

    at_restart = restored.next_child(270_000, market(), False)
    assert at_restart is not None and at_restart.quantity == D("0.05")
    assert restored.next_child(271_000, market(), False) is None
    restored.children.append(5)
    restored.observe([order(i, "0.05", "0.05") for i in range(1, 6)])
    # Slot 6 at 5 min: 0.30 - 0.25 = 0.05.
    slot_six = restored.next_child(300_000, market(), False)
    assert slot_six is not None and slot_six.quantity == D("0.05")
    assert restored.executed == D("0.25")


def test_state_round_trips_through_its_saved_form() -> None:
    algo = state(vp(Urgency.HIGH, limit_price=None, futures=True))
    algo.children = [7, 8]
    algo.last_error = "insufficient_balance"
    assert state_from_dict(algo.to_dict()) == algo


# --- Backtest engine --------------------------------------------------------------------------


def _engine(half_spread: str = "0") -> Engine:
    settings = BacktestSettings(
        symbol=SYMBOL,
        initial_balances={"USDT": D("10000000"), "BTC": D("0")},
        fees=FeeSchedule(maker=D("0"), taker=D("0")),
        slippage_bps=D("0"),
        half_spread_bps=D(half_spread),
    )
    return Engine(settings, SYMBOLS)


def _bar(i: int, o: float = 100.0, low: float | None = None, v: float = 1000.0) -> Candle:
    low = o if low is None else low
    return Candle(t=T0 + i * MIN, o=o, h=max(o, 100.0), l=low, c=100.0, v=v)


def _run(
    engine: Engine,
    bars: list[Candle],
    intents: Mapping[int, Sequence[Mapping[str, object]]],
) -> None:
    for index, bar in enumerate(bars):
        engine.process(bar)
        for intent in intents.get(index, []):
            engine.submit([intent], bar)


def test_twap_in_a_backtest_fills_10_slices_of_0_05() -> None:
    # Placed at candle 0. Each child fills at the next candle's open (100). 11 candles.
    engine = _engine()
    bars = [_bar(i) for i in range(12)]
    _run(
        engine,
        bars,
        {0: [{"algo": {"kind": "TWAP", "side": "BUY", "quantity": "0.5", "duration_s": 600}}]},
    )
    algo = engine.algos.states[0]
    assert algo.status is AlgoStatus.FINISHED
    children = [engine.account.order(i) for i in algo.children]
    assert len(children) == 10
    assert {str(c.orig_qty) for c in children} == {"0.05"}
    assert algo.executed == D("0.5")
    assert algo.average_price == D("100")
    assert engine.wallet.balance("BTC").free == D("0.5")
    assert engine.wallet.balance("USDT").free == D("9999950")


def test_a_limit_that_never_trades_sends_growing_slices_and_expires() -> None:
    # 1 BTC over 600 s, limit 99, every candle at 100: nothing fills. Slot k sends 0.1 k, since
    # nothing filled. Slot 1 is 9.9 USDT, above the minimum. The children are 0.1 ... 1.0 (slot
    # 1 at candle 0 up to slot 10 at candle 9), and the order expires at 600 s with 0 executed.
    engine = _engine()
    bars = [_bar(i) for i in range(12)]
    intent = {
        "algo": {
            "kind": "TWAP",
            "side": "BUY",
            "quantity": "1",
            "duration_s": 600,
            "limit_price": "99",
        }
    }
    _run(engine, bars, {0: [intent]})
    algo = engine.algos.states[0]
    assert algo.status is AlgoStatus.EXPIRED
    assert algo.executed == D("0")
    children = [engine.account.order(i) for i in algo.children]
    assert [str(c.orig_qty) for c in children] == [
        "0.1",
        "0.2",
        "0.3",
        "0.4",
        "0.5",
        "0.6",
        "0.7",
        "0.8",
        "0.9",
        "1",
    ]
    assert all(c.status is OrderStatus.EXPIRED for c in children)


def test_the_end_expires_the_rest_after_a_partial_fill() -> None:
    # 1 BTC over 600 s with limit 99: slots of 0.1 (a 0.05 child at 99 is 4.95 USDT, under the
    # 5 USDT minimum notional). Slot 1 (0.1) rests from candle 0. Candle 1 opens at 98, under the
    # limit, so it fills 0.1 at 98. Slot 2 sends 0.2 - 0.1 = 0.1 at candle 1 and nothing trades
    # again, so at 600 s the rest expires: executed 0.1, average price 98.
    engine = _engine()
    bars = [_bar(0), _bar(1, o=98.0, low=98.0)] + [_bar(i) for i in range(2, 12)]
    intent = {
        "algo": {
            "kind": "TWAP",
            "side": "BUY",
            "quantity": "1",
            "duration_s": 600,
            "limit_price": "99",
        }
    }
    _run(engine, bars, {0: [intent]})
    algo = engine.algos.states[0]
    assert algo.status is AlgoStatus.EXPIRED
    assert algo.executed == D("0.1")
    assert algo.average_price == D("98")


@pytest.mark.parametrize(
    ("urgency", "expected"),
    [("LOW", "50"), ("MEDIUM", "100"), ("HIGH", "200")],
)
def test_vp_in_a_backtest_sizes_each_slice_from_the_last_minute(
    urgency: str, expected: str
) -> None:
    # Candle 0 traded 1,000 BTC. Slot 1 (candle 1) sends the share of it. Candle 1 then traded
    # 2,000 BTC, so slot 2 (candle 2) sends the share of 2,000: LOW 100 (not 50).
    engine = _engine()
    bars = [_bar(0), _bar(1, v=2000.0)] + [_bar(i) for i in range(2, 6)]
    intent = {
        "algo": {
            "kind": "VP",
            "side": "BUY",
            "quantity": "5000",
            "duration_s": 1200,
            "urgency": urgency,
        }
    }
    _run(engine, bars, {0: [intent]})
    algo = engine.algos.states[0]
    first = engine.account.order(algo.children[0])
    assert first.orig_qty == D(expected)
    if urgency == "LOW":
        second = engine.account.order(algo.children[1])
        assert second.orig_qty == D("100")


def test_a_cancel_intent_stops_the_order_and_keeps_the_fills() -> None:
    # Slots 1, 2 and 3 are placed at candles 0, 1, 2 and fill at candles 1, 2, 3: 0.15 by then.
    # Slot 4 goes out at candle 3 (before the cancel). The cancel at candle 3 cancels that open
    # child, and the order is CANCELLED with the 0.15 kept.
    engine = _engine()
    bars = [_bar(i) for i in range(6)]
    intents = {
        0: [{"algo": {"kind": "TWAP", "side": "BUY", "quantity": "0.5", "duration_s": 600}}],
        3: [{"algo_cancel": 1}],
    }
    _run(engine, bars, intents)
    algo = engine.algos.states[0]
    assert algo.status is AlgoStatus.CANCELLED
    assert algo.executed == D("0.15")
    assert len(algo.children) == 4
    assert engine.account.order(algo.children[-1]).status is OrderStatus.CANCELED


def test_a_refused_algo_intent_is_rejected_not_placed() -> None:
    engine = _engine()
    bars = [_bar(i) for i in range(3)]
    _run(
        engine,
        bars,
        {0: [{"algo": {"kind": "TWAP", "side": "BUY", "quantity": "0.5", "duration_s": 100}}]},
    )
    assert engine.algos.states == []
    assert engine.rejected and engine.rejected[0].code == ErrorCode.ALGO_LIMIT


def test_the_spot_child_is_tagged_with_the_algo_id() -> None:
    engine = _engine()
    bars = [_bar(i) for i in range(3)]
    _run(
        engine,
        bars,
        {0: [{"algo": {"kind": "TWAP", "side": "BUY", "quantity": "0.5", "duration_s": 600}}]},
    )
    child = engine.account.order(engine.algos.states[0].children[0])
    assert child.source is OrderSource.ALGO
    assert child.source_id == "1"
    assert child.time_in_force is None


def _futures_engine() -> Engine:
    table = load_bracket_book(
        {
            "version": "b1",
            "generic": {
                "approximate": True,
                "brackets": [
                    {"floor": "0", "cap": None, "max_leverage": 125, "mmr": "0.004", "cum": "0"}
                ],
            },
            "symbols": {},
        }
    )
    run = FuturesRun(
        leverage=10,
        margin_mode=MarginMode.ISOLATED,
        position_mode=PositionMode.ONE_WAY,
        trigger_price_type="LAST",
        brackets=table,
        marks={},
        funding=(),
        step_ms=MIN,
    )
    settings = BacktestSettings(
        symbol=SYMBOL,
        initial_balances={"USDT": D("100000")},
        fees=FeeSchedule(maker=D("0"), taker=D("0")),
        slippage_bps=D("0"),
        futures=run,
    )
    return Engine(settings, SYMBOLS)


def test_futures_twap_in_a_backtest_sends_one_slice_a_minute() -> None:
    # 0.1 BTC over 600 s at 50,000: 10 slices of 0.01 (notional 500 each, but the check is on the
    # whole order: 5,000 > 1,000). Each fills at the next open, so the long is 0.1 at 50,000.
    engine = _futures_engine()
    bars = [
        Candle(t=T0 + i * MIN, o=50000.0, h=50000.0, l=50000.0, c=50000.0, v=1000.0)
        for i in range(12)
    ]
    intent = {"algo": {"kind": "TWAP", "side": "BUY", "quantity": "0.1", "duration_s": 600}}
    _run(engine, bars, {0: [intent]})
    algo = engine.algos.states[0]
    assert algo.status is AlgoStatus.FINISHED
    assert algo.executed == D("0.1")
    assert algo.average_price == D("50000")
    assert {str(engine.account.order(i).orig_qty) for i in algo.children} == {"0.01"}
    assert engine.futures_account is not None
    assert engine.futures_account.net_size(SYMBOL) == D("0.1")
