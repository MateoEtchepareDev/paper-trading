"""F14 tester: hand-built scenarios against Binance spot behaviour, plus a replay of the recording.

The three bugs these checks found (off-tick depth price, off-step level quantities, duplicate
trades) were fixed in F14 fix round 2; their tests now pass as regular tests.
"""

import asyncio
import random
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from typing import cast

from papertrading.adapters.outbound.market_data.replay_stream import ReplayStream, read_recording
from papertrading.application.live_matching import LiveMatchingService
from papertrading.domain.exchange.account import Account
from papertrading.domain.exchange.book import OrderBook
from papertrading.domain.exchange.book_matcher import BookMatcher, BookSettings
from papertrading.domain.exchange.events import EventType
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.symbols import LotSizeFilter, SymbolInfo
from papertrading.domain.exchange.wallet import Wallet
from papertrading.domain.models import Fill, Order, OrderStatus, OrderType, Side, TimeInForce

from ..fixtures import BTCUSDT
from .test_book_matcher import book, limit, make, maker, market, stop, trade

GTC = TimeInForce.GTC
IOC = TimeInForce.IOC
FOK = TimeInForce.FOK
ZERO = D("0")

# Step 0.001 variant for the quote-order and rounding checks (the fixture uses 0.00001).
STEP = LotSizeFilter(min_qty=D("0.001"), max_qty=D("9000"), step_size=D("0.001"))
SYM_STEP: SymbolInfo = replace(BTCUSDT, lot_size=STEP, market_lot_size=STEP)
SYMS_STEP: dict[str, SymbolInfo] = {"BTCUSDT": SYM_STEP}
RECORDING = Path(__file__).resolve().parents[2] / "fixtures" / "streams" / "btcusdt_60s.jsonl"


def make_step(balances: dict[str, str] | None = None) -> tuple[Account, BookMatcher, Wallet]:
    wallet = Wallet({k: D(v) for k, v in (balances or {"USDT": "100000", "BTC": "10"}).items()})
    account = Account(wallet, SYMS_STEP, FeeSchedule(), owner_id="test")
    return account, BookMatcher(account, BookSettings(), SYMS_STEP), wallet


def pv(fills: list[Fill]) -> list[tuple[D, D]]:
    """(price, qty) as Decimals, so that trailing zeros do not matter."""
    return [(f.price, f.qty) for f in fills]


def bal(wallet: Wallet, asset: str) -> tuple[D, D]:
    b = wallet.balance(asset)
    return b.free, b.locked


# Scenario 1: market orders against the book, taker fees, quoteOrderQty.


def test_s1_market_buy_1_5_walks_two_levels_and_charges_btc_fee() -> None:
    account, matcher, wallet = make()
    matcher.on_book(book(1000, asks=[("100", "1"), ("101", "1")]))
    order = matcher.place(market(Side.BUY, qty="1.5"), now=1000)
    fills = account.fills()
    assert pv(fills) == [(D("100"), D("1")), (D("101"), D("0.5"))]
    assert [f.commission for f in fills] == [D("0.001"), D("0.0005")]
    assert {f.commission_asset for f in fills} == {"BTC"}
    assert all(not f.is_maker for f in fills)
    assert order.status is OrderStatus.FILLED
    # 100 + 50.5 = 150.5 USDT spent; 1.5 BTC bought less 0.0015 BTC fee.
    assert bal(wallet, "USDT") == (D("99849.5"), ZERO)
    assert bal(wallet, "BTC") == (D("11.4985"), ZERO)


def test_s1_market_sell_whole_free_btc_leaves_dust() -> None:
    # Free 1.2345 BTC; sell the largest step multiple (1.234), keep 0.0005 dust.
    account, matcher, wallet = make_step({"USDT": "100000", "BTC": "1.2345"})
    matcher.on_book(book(1000, asks=[("101", "1")], bids=[("100", "1"), ("99", "1")]))
    order = matcher.place(market(Side.SELL, qty="1.234"), now=1000)
    fills = account.fills()
    assert pv(fills) == [(D("100"), D("1")), (D("99"), D("0.234"))]
    # Fee in USDT: 100 * 0.001 = 0.1; 23.166 * 0.001 = 0.023166 (8 dp, round down).
    assert [f.commission_asset for f in fills] == ["USDT", "USDT"]
    assert fills[0].commission == D("0.1")
    assert fills[1].commission == D("0.023166")
    assert order.status is OrderStatus.FILLED
    assert bal(wallet, "BTC") == (D("0.0005"), ZERO)
    # 100000 + (100 - 0.1) + (23.166 - 0.023166) = 100123.042834
    assert bal(wallet, "USDT") == (D("100123.042834"), ZERO)


def test_s1_quote_order_qty_150_5_on_step_0_001() -> None:
    account, matcher, wallet = make_step()
    matcher.on_book(book(1000, asks=[("100", "1"), ("101", "1")]))
    order = matcher.place(market(Side.BUY, quote="150.5"), now=1000)
    fills = account.fills()
    # Level 1: cap 150.5/100 = 1.505 -> min(1, 1.505) = 1. Level 2: 50.5/101 = 0.5 exactly.
    assert pv(fills) == [(D("100"), D("1")), (D("101"), D("0.5"))]
    assert sum((f.quote_qty for f in fills), ZERO) == D("150.5")
    assert order.executed_qty == D("1.5")
    assert order.status is OrderStatus.FILLED
    assert bal(wallet, "USDT") == (D("99849.5"), ZERO)


def test_s1_sell_quote_walks_the_bids_and_receives_at_most_the_quote() -> None:
    # F15: a SELL MARKET by quote receives at most the quote, walking the bids (AC2).
    account, matcher, _ = make_step()
    matcher.on_book(book(1000, asks=[("101", "1")], bids=[("100", "0.5"), ("99", "1")]))
    order = matcher.place(market(Side.SELL, quote="75"), now=1000)
    assert pv(account.fills()) == [(D("100"), D("0.5")), (D("99"), D("0.252"))]
    received = sum((f.price * f.qty for f in account.fills()), D("0"))
    assert received <= D("75")
    assert order.status is OrderStatus.FILLED
    assert account.lock_of(order.order_id) is None


# Scenario 2: rounding. Fill quantities on the step grid, prices on the tick.


def test_s2_quote_walk_rounds_last_level_down_to_step() -> None:
    account, matcher, _ = make_step()
    matcher.on_book(book(1000, asks=[("100", "0.5"), ("101", "0.3"), ("102", "1")]))
    order = matcher.place(market(Side.BUY, quote="150"), now=1000)
    fills = account.fills()
    # Last level: 69.7 / 102 = 0.68333... -> 0.683 on the 0.001 step.
    assert pv(fills) == [(D("100"), D("0.5")), (D("101"), D("0.3")), (D("102"), D("0.683"))]
    assert all(f.qty % STEP.step_size == 0 for f in fills)
    assert order.status is OrderStatus.FILLED


def test_s2_level_qty_off_step_grid_still_fills_on_step() -> None:
    account, matcher, _ = make_step()
    matcher.on_book(book(1000, asks=[("100", "0.3335"), ("101", "1")]))
    matcher.place(market(Side.BUY, qty="0.5"), now=1000)
    assert all(f.qty % STEP.step_size == 0 for f in account.fills())


def test_s2_depth_exceeded_price_is_on_tick() -> None:
    account, matcher, _ = make()
    matcher.on_book(book(1000, asks=[("100.5", "0.5"), ("101", "0.2")]))
    matcher.place(market(Side.BUY, qty="1"), now=1000)
    tick = BTCUSDT.price_filter.tick_size
    assert all(f.price % tick == 0 for f in account.fills())


# Scenario 3: resting buy at 100, touch, strict trades, maker fees.


def test_s3_resting_buy_fills_strictly_through_and_maker_fees() -> None:
    account, matcher, wallet = make()
    matcher.on_book(book(800, asks=[("101", "1")], bids=[("98", "1")]))
    order = matcher.place(limit(Side.BUY, "100", "1"), now=1000)
    assert matcher.on_trade(trade(1100, "100", "5")) == []  # touch: no fill
    first = matcher.on_trade(trade(1200, "99.99", "0.4"))
    second = matcher.on_trade(trade(1300, "99.99", "0.4"))  # distinct time: a new trade
    third = matcher.on_trade(trade(1400, "99", "5"))
    assert pv(first) == [(D("100"), D("0.4"))]
    assert pv(second) == [(D("100"), D("0.4"))]
    assert pv(third) == [(D("100"), D("0.2"))]
    assert [f.is_maker for f in account.fills()] == [True, True, True]
    assert [f.commission for f in account.fills()] == [D("0.0004"), D("0.0004"), D("0.0002")]
    assert order.status is OrderStatus.FILLED
    assert matcher.on_trade(trade(1500, "98", "5")) == []  # nothing left to fill
    assert bal(wallet, "USDT") == (D("99900"), ZERO)
    assert bal(wallet, "BTC") == (D("10.999"), ZERO)


def test_s3_identical_duplicate_trade_is_used_once() -> None:
    _, matcher, _ = make()
    matcher.on_book(book(800, asks=[("101", "1")], bids=[("98", "1")]))
    matcher.place(limit(Side.BUY, "100", "1"), now=1000)
    first = matcher.on_trade(trade(1200, "99.99", "0.4", trade_id="7"))
    duplicate = matcher.on_trade(trade(1200, "99.99", "0.4", trade_id="7"))
    assert pv(first) == [(D("100"), D("0.4"))]
    assert duplicate == []


# Scenario 4: cancel during a partial fill.


def test_s4_cancel_after_partial_fill_releases_exact_remainder() -> None:
    account, matcher, wallet = make()
    matcher.on_book(book(800, asks=[("101", "1")], bids=[("98", "1")]))
    order = matcher.place(limit(Side.BUY, "100", "1"), now=1000)
    matcher.on_trade(trade(1100, "99", "0.4"))
    assert bal(wallet, "USDT") == (D("99900"), D("60"))
    matcher.cancel(order.order_id, 1200)
    assert order.status is OrderStatus.CANCELED
    assert order.executed_qty == D("0.4")
    assert bal(wallet, "USDT") == (D("99960"), ZERO)
    assert matcher.on_trade(trade(1300, "99", "5")) == []
    assert len(account.fills()) == 1


# Scenario 5: OCO sell, 110 limit maker and 90 stop.


def test_s5_oco_stop_leg_triggers_walks_bids_and_expires_limit_first() -> None:
    account, matcher, wallet = make()
    matcher.on_book(book(1000, asks=[("100", "1")], bids=[("88", "0.5"), ("87", "1")]))
    upper, lower = account.place_oco(
        maker(Side.SELL, "110", "1"),
        stop(Side.SELL, OrderType.STOP_LOSS, "1", stop_price="90"),
        D("100"),
        1000,
    )
    fills = matcher.on_trade(trade(1100, "89", "0.1", Side.SELL))
    assert pv(fills) == [(D("88"), D("0.5")), (D("87"), D("0.5"))]
    assert all(not f.is_maker for f in fills)
    assert upper.status is OrderStatus.EXPIRED
    assert lower.status is OrderStatus.FILLED
    assert bal(wallet, "BTC") == (D("9"), ZERO)
    # 44 - 0.044 + 43.5 - 0.0435 = 87.4125
    assert bal(wallet, "USDT") == (D("100087.4125"), ZERO)
    events = matcher.drain_events()
    expired_ids = [e.order_id for e in events if e.type is EventType.ORDER_EXPIRED]
    assert upper.order_id in expired_ids


def test_s5_oco_limit_leg_fill_at_111_expires_stop() -> None:
    account, matcher, wallet = make()
    matcher.on_book(book(1000, asks=[("100", "1")], bids=[("88", "1")]))
    upper, lower = account.place_oco(
        maker(Side.SELL, "110", "1"),
        stop(Side.SELL, OrderType.STOP_LOSS, "1", stop_price="90"),
        D("100"),
        1000,
    )
    fills = matcher.on_trade(trade(1100, "111", "1", Side.BUY))
    assert pv(fills) == [(D("110"), D("1"))]
    assert fills[0].is_maker
    assert fills[0].commission == D("0.11")
    assert upper.status is OrderStatus.FILLED
    assert lower.status is OrderStatus.EXPIRED
    assert bal(wallet, "USDT") == (D("100109.89"), ZERO)
    assert bal(wallet, "BTC") == (D("9"), ZERO)


# Scenario 6: trailing sell, 500 bips (5%), activation at 105.


def test_s6_trailing_sell_triggers_at_104_4_not_at_104_6() -> None:
    _, matcher, _ = make()
    matcher.on_trade(trade(500, "100", "0.1"))  # last price 100 before placing
    matcher.on_book(book(1000, asks=[("106", "1")], bids=[("104.4", "0.6"), ("104", "1")]))
    order = matcher.place(
        stop(Side.SELL, OrderType.STOP_LOSS, "1", stop_price="105", trailing=500), now=1000
    )
    assert matcher.on_trade(trade(1100, "104", "0.1", Side.SELL)) == []
    assert matcher.on_trade(trade(1200, "106", "0.1", Side.BUY)) == []  # activates, peak 106
    assert matcher.on_trade(trade(1300, "110", "0.1", Side.BUY)) == []  # peak 110, stop 104.5
    assert matcher.on_trade(trade(1400, "104.6", "0.1", Side.SELL)) == []  # above 104.5
    assert order.status is OrderStatus.NEW
    fills = matcher.on_trade(trade(1500, "104.4", "0.1", Side.SELL))
    assert pv(fills) == [(D("104.4"), D("0.6")), (D("104"), D("0.4"))]
    assert order.status is OrderStatus.FILLED


# Scenario 7: FOK and IOC buy 2 at 101 against asks 100x1, 101x0.5.


def test_s7_fok_buy_2_at_101_expires_with_no_fill_and_releases_funds() -> None:
    account, matcher, wallet = make()
    matcher.on_book(book(1000, asks=[("100", "1"), ("101", "0.5")]))
    order = matcher.place(limit(Side.BUY, "101", "2", FOK), now=1000)
    assert order.status is OrderStatus.EXPIRED
    assert order.executed_qty == ZERO
    assert account.fills() == []
    assert bal(wallet, "USDT") == (D("100000"), ZERO)
    assert bal(wallet, "BTC") == (D("10"), ZERO)


def test_s7_ioc_buy_2_at_101_fills_1_5_and_expires_the_rest() -> None:
    account, matcher, wallet = make()
    matcher.on_book(book(1000, asks=[("100", "1"), ("101", "0.5")]))
    order = matcher.place(limit(Side.BUY, "101", "2", IOC), now=1000)
    assert pv(account.fills()) == [(D("100"), D("1")), (D("101"), D("0.5"))]
    assert order.executed_qty == D("1.5")
    assert order.status is OrderStatus.EXPIRED
    assert bal(wallet, "USDT") == (D("99849.5"), ZERO)
    assert bal(wallet, "BTC") == (D("11.4985"), ZERO)


# Scenario 8: crossed book, one level shrinks then grows back.


def test_s8_crossing_two_levels_then_shrink_and_regrow_fills_only_the_increment() -> None:
    _, matcher, wallet = make()
    matcher.on_book(book(1000, asks=[("100", "1")], bids=[("98", "1")]))
    order = matcher.place(limit(Side.BUY, "99", "1"), now=1000)
    crossed = matcher.on_book(book(1100, asks=[("98.5", "0.3"), ("98.7", "0.2")]))
    assert pv(crossed) == [(D("99"), D("0.5"))]
    shrunk = matcher.on_book(book(1200, asks=[("98.5", "0.1"), ("98.7", "0.2")]))
    assert shrunk == []
    regrown = matcher.on_book(book(1300, asks=[("98.5", "0.5"), ("98.7", "0.2")]))
    assert pv(regrown) == [(D("99"), D("0.2"))]
    assert order.executed_qty == D("0.7")
    # Reserve 99 locked; 0.7 x 99 = 69.3 leaves the lock, so free stays 99901, locked 0.3 x 99.
    assert bal(wallet, "USDT") == (D("99901"), D("29.7"))


# Scenario 9: replay the real recording through LiveMatchingService with 20 random orders.


class _Run:
    def __init__(self, account: Account, wallet: Wallet, orders: list[Order]) -> None:
        self.account = account
        self.wallet = wallet
        self.orders = orders


async def _replay(seed: int) -> _Run:
    events = read_recording(RECORDING)
    first_book = next(i for i, e in enumerate(events) if isinstance(e, OrderBook))
    rng = random.Random(seed)
    picks = set(rng.sample(range(first_book + 1, len(events)), 20))
    clock = [0]
    wallet = Wallet({"USDT": D("100000"), "BTC": D("10")})
    symbols = {"BTCUSDT": BTCUSDT}
    account = Account(wallet, symbols, FeeSchedule(), owner_id="test")
    service = LiveMatchingService(ReplayStream(events), account, symbols, clock=lambda: clock[0])
    # Keep ensure() from starting a second consumer of the replay stream.
    service._run_task = cast(  # pyright: ignore[reportPrivateUsage]
        asyncio.Task[None], asyncio.get_running_loop().create_future()
    )
    orders: list[Order] = []
    for idx, event in enumerate(events):
        clock[0] = event.time
        await service.handle(event)
        if idx not in picks:
            continue
        current = service.latest_book("BTCUSDT")
        assert current is not None
        side = rng.choice([Side.BUY, Side.SELL])
        qty = D(rng.randint(20, 200)) * D("0.00001")
        ref = current.best_bid() if side is Side.BUY else current.best_ask()
        offset = D(rng.randint(0, 50)) * D("0.01")
        if rng.random() < 0.5 or ref is None:
            req = market(side, qty=str(qty))
        else:
            price = ref - offset if side is Side.BUY else ref + offset
            req = limit(side, str(price), str(qty), GTC)
        orders.append(await service.place(req))
    return _Run(account, wallet, orders)


def _signature(run: _Run) -> list[tuple[object, ...]]:
    fills = [
        (
            f.trade_id,
            f.order_id,
            f.side.value,
            f.price,
            f.qty,
            f.quote_qty,
            f.commission,
            f.commission_asset,
            f.is_maker,
        )
        for f in run.account.fills()
    ]
    orders = [(o.order_id, o.status.value, o.executed_qty, o.orig_qty) for o in run.orders]
    return [*fills, *orders]


def test_s9_replay_recording_with_20_random_orders_reconciles() -> None:
    run = asyncio.run(_replay(0))
    fills = run.account.fills()
    assert len(run.orders) == 20
    assert len(fills) > 0

    usdt_delta = btc_delta = ZERO
    for f in fills:
        if f.side is Side.BUY:
            usdt_delta -= f.quote_qty
            btc_delta += f.qty
        else:
            usdt_delta += f.quote_qty
            btc_delta -= f.qty
        if f.commission_asset == "BTC":
            btc_delta -= f.commission
        else:
            usdt_delta -= f.commission
    usdt_free, usdt_locked = bal(run.wallet, "USDT")
    btc_free, btc_locked = bal(run.wallet, "BTC")
    assert usdt_free + usdt_locked - D("100000") == usdt_delta
    assert btc_free + btc_locked - D("10") == btc_delta

    for asset in ("USDT", "BTC"):
        free, locked = bal(run.wallet, asset)
        assert free >= ZERO and locked >= ZERO
    assert run.account.locked_by_asset().get("USDT", ZERO) == usdt_locked
    assert run.account.locked_by_asset().get("BTC", ZERO) == btc_locked

    for o in run.orders:
        assert o.executed_qty <= o.orig_qty


def test_s9_replay_is_deterministic_across_two_runs() -> None:
    first = asyncio.run(_replay(0))
    second = asyncio.run(_replay(0))
    assert _signature(first) == _signature(second)
    assert len(_signature(first)) > 20
