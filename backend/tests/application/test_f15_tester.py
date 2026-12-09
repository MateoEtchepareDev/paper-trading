"""F15 tester: 50 seeded random orders replayed over the recorded BTCUSDT stream, a restart after 25
of them, a save that fails on a fill write, the wallet rules, percent sizes, the MCP output limits
and the unrealised P&L identity. Money is read back from the ledger on disk after each phase."""

import random
from collections import Counter, defaultdict
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pytest
from adapters.test_f15_mcp import base_tools, call, text_of

from application.paper_support import (
    Clock,
    FailingStore,
    QueueStream,
    book_event,
    catalog_for,
    trade,
)
from papertrading.adapters.inbound.mcp.server import build_mcp_server
from papertrading.adapters.inbound.mcp.trading_tools import TradingTools
from papertrading.adapters.outbound.market_data.replay_stream import ReplayStream, read_recording
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.trading_store import SqliteTradingStore
from papertrading.application.paper_book import PaperBook
from papertrading.application.ports import StreamEvent, TradingChange
from papertrading.application.trading import PlaceArgs, Trading
from papertrading.application.wallets import WalletService
from papertrading.domain.errors import DomainError
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.wallet import WalletKind
from papertrading.domain.models import OrderStatus, OrderType, Side, TimeInForce

D = Decimal
FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "streams" / "btcusdt_60s.jsonl"
SYMBOL = "BTCUSDT"
FEES = {SYMBOL: FeeSchedule(maker=D("0.001"), taker=D("0.001"))}
INITIAL = {"USDT": D("100000"), "BTC": D("2")}
STEP = D("0.00001")
ORDERS = 50
KINDS = [
    "market_qty",
    "market_quote_buy",
    "market_quote_sell",
    "market_percent",
    "limit_gtc",
    "limit_ioc",
    "limit_fok",
    "limit_maker",
    "stop_limit",
    "stop_market",
    "oco",
    "trailing",
    "cancel",
]


class FillFailingStore(FailingStore):
    """Fails on the Nth commit that writes a fill (a ledger row of kind trade), before anything is
    written, so the save is all or nothing."""

    def __init__(self, inner: SqliteTradingStore, fail_on_fill: int | None) -> None:
        super().__init__(inner, None)
        self.fail_on_fill = fail_on_fill
        self.fill_writes = 0

    def commit(self, change: TradingChange) -> None:
        if any(row.kind == "trade" for row in change.ledger):
            self.fill_writes += 1
            if self.fill_writes == self.fail_on_fill:
                raise OSError("disk full (test): fill write")
        self.inner.commit(change)


def build(
    path: Path, clock: Clock, fail_on_fill: int | None = None
) -> tuple[PaperBook, FillFailingStore]:
    store = FillFailingStore(SqliteTradingStore(Database(path)), fail_on_fill)

    async def catalog():  # type: ignore[no-untyped-def]
        return await catalog_for(FEES)

    book = PaperBook(store, QueueStream, catalog, clock, INITIAL)
    return book, store


async def start(
    path: Path, clock: Clock, fail_on_fill: int | None = None
) -> tuple[PaperBook, FillFailingStore, Trading, WalletService]:
    book, store = build(path, clock, fail_on_fill)
    await book.ensure_started()
    return book, store, Trading(book), WalletService(book)


def q2(value: Decimal) -> Decimal:
    return value.quantize(D("0.01"))


def build_args(kind: str, rng: random.Random, last: Decimal) -> PlaceArgs:
    side = rng.choice([Side.BUY, Side.SELL])
    sign = D(-1) if side is Side.SELL else D(1)
    qty = D(rng.randint(10, 400)) * STEP
    quote = D(rng.randint(10, 800))
    if kind == "market_qty":
        return PlaceArgs(SYMBOL, side, OrderType.MARKET, quantity=qty)
    if kind == "market_quote_buy":
        return PlaceArgs(SYMBOL, Side.BUY, OrderType.MARKET, quote=quote)
    if kind == "market_quote_sell":
        return PlaceArgs(SYMBOL, Side.SELL, OrderType.MARKET, quote=quote)
    if kind == "market_percent":
        return PlaceArgs(SYMBOL, side, OrderType.MARKET, percent=D(rng.randint(5, 100)))
    if kind.startswith("limit_") or kind == "limit_maker":
        price = q2(last * (1 + D(rng.randint(-30, 30)) / 1000))
        if kind == "limit_maker":
            return PlaceArgs(SYMBOL, side, OrderType.LIMIT_MAKER, quantity=qty, price=price)
        tif = {"limit_gtc": TimeInForce.GTC, "limit_ioc": TimeInForce.IOC}.get(
            kind, TimeInForce.FOK
        )
        return PlaceArgs(SYMBOL, side, OrderType.LIMIT, quantity=qty, price=price, tif=tif)
    if kind == "stop_limit":
        stop = q2(last * (1 + sign * D(rng.randint(5, 40)) / 1000))
        price = q2(stop * (1 + sign * D("0.003")))
        return PlaceArgs(
            SYMBOL,
            side,
            OrderType.STOP_LOSS_LIMIT,
            quantity=qty,
            stop=stop,
            price=price,
            tif=TimeInForce.GTC,
        )
    if kind == "stop_market":
        stop = q2(last * (1 + sign * D(rng.randint(5, 40)) / 1000))
        return PlaceArgs(SYMBOL, side, OrderType.STOP_LOSS, quantity=qty, stop=stop)
    if kind == "oco":
        stop = q2(last * (1 + sign * D("0.02")))
        take_profit = q2(last * (1 - sign * D("0.02")))
        price = q2(stop * (1 + sign * D("0.005"))) if rng.random() < 0.5 else None
        return PlaceArgs(
            SYMBOL, side, quantity=qty, stop=stop, take_profit=take_profit, price=price
        )
    # trailing: a stop on the far side of the market, trailing 0.5% to 5%.
    stop = q2(last * (1 - sign * D("0.01")))
    return PlaceArgs(
        SYMBOL,
        side,
        OrderType.STOP_LOSS,
        quantity=qty,
        stop=stop,
        trailing_bips=rng.randint(50, 500),
    )


async def place_random(
    book: PaperBook, trading: Trading, rng: random.Random, out: Counter[str]
) -> None:
    out["placed"] += 1
    kind = rng.choice(KINDS)
    last = book.live.last_price(SYMBOL) or D("47000")
    try:
        if kind == "cancel":
            open_ids = sorted(o.order_id for o in book.account.open_orders())
            if open_ids:
                await trading.cancel(rng.choice(open_ids))
                out["cancel"] += 1
                return
            kind = "limit_gtc"
        await trading.place(build_args(kind, rng, last))
        out[f"{kind} ok"] += 1
    except DomainError as err:
        out[f"reject {err.info.code}"] += 1
    except OSError:
        out["save failed"] += 1


async def play(
    book: PaperBook,
    trading: Trading,
    clock: Clock,
    events: list[StreamEvent],
    slots: set[int],
    rng: random.Random,
    out: Counter[str],
    offset: int = 0,
) -> None:
    """Feed the recorded events to the matcher in order; after event `index` (global), place one
    random order when `index` is one of the slots."""
    index = offset - 1
    async for event in ReplayStream(events).events():
        index += 1
        clock.now = max(clock.now, event.time)
        try:
            await book.live.handle(event)
        except OSError:
            out["save failed"] += 1
        if index in slots:
            await place_random(book, trading, rng, out)


def order_slots(events: list[StreamEvent]) -> set[int]:
    first_book = next(i for i, e in enumerate(events) if type(e).__name__ == "OrderBook")
    span = len(events) - first_book
    return {first_book + k * span // (ORDERS + 1) for k in range(1, ORDERS + 1)}


def assert_money(book: PaperBook, store: FailingStore) -> None:
    rows = store.ledger(None, 1_000_000, 0)
    free_sum: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    locked_sum: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    fee_sum: dict[str, Decimal] = defaultdict(Decimal)
    start: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    for row in rows:
        key = (row.wallet, row.asset)
        free_sum[key] += row.free_delta
        locked_sum[key] += row.locked_delta
        if row.kind == "fee":
            fee_sum[row.asset] += -row.free_delta
        if row.kind == "top_up":
            start[key] += row.free_delta
    # The first top_up rows are the starting balances; the ledger deltas start from zero.
    assert {k[1]: v for k, v in start.items()} == INITIAL

    held = {(b.wallet, b.asset): b for b in book.balances()}
    for key in set(free_sum) | set(locked_sum) | set(held):
        bal = held.get(key)
        free, locked = (bal.free, bal.locked) if bal else (D(0), D(0))
        assert free_sum[key] == free, f"free {key}: ledger {free_sum[key]} vs {free}"
        assert locked_sum[key] == locked, f"locked {key}: ledger {locked_sum[key]} vs {locked}"
    for bal in book.balances():
        assert bal.free >= 0 and bal.locked >= 0, bal

    fill_fees: dict[str, Decimal] = defaultdict(Decimal)
    for fill in book.account.fills():
        fill_fees[fill.commission_asset] += fill.commission
    assert {a: v for a, v in fee_sum.items() if v} == {a: v for a, v in fill_fees.items() if v}

    # The open orders' reported locks add up exactly to the wallet's locked balance
    # (an OCO pair's shared lock is reported once, on its first open leg).
    locks: dict[str, Decimal] = defaultdict(Decimal)
    for order in book.account.open_orders():
        lock = book.account.lock_of(order.order_id)
        if lock is not None:
            locks[lock[0]] += lock[1]
    spot_locked = {b.asset: b.locked for b in book.wallets.spot.balances()}
    for asset in set(locks) | set(spot_locked):
        assert spot_locked.get(asset, D(0)) == locks.get(asset, D(0)), (asset, locks, spot_locked)


def summary(book: PaperBook) -> dict[str, int]:
    orders = book.account.history() + book.account.open_orders()
    return {
        "orders": len(orders),
        "open": len(book.account.open_orders()),
        "partial open": sum(
            1 for o in book.account.open_orders() if o.status is OrderStatus.PARTIALLY_FILLED
        ),
        "trailing open": sum(1 for o in book.account.open_orders() if o.trailing_delta is not None),
        "fills": len(book.account.fills()),
    }


async def test_fifty_random_orders_reconcile_to_the_ledger(tmp_path: Path) -> None:
    events = read_recording(FIXTURE)
    clock = Clock(events[0].time)
    book, store, trading, _ = await start(tmp_path / "db.sqlite", clock)
    out: Counter[str] = Counter()
    await play(book, trading, clock, events, order_slots(events), random.Random(1), out)
    assert out["placed"] == ORDERS
    assert_money(book, store)
    assert summary(book)["fills"] > 0
    for position in await trading.positions():
        if position.avg_cost is None or position.last_price is None:
            continue
        exact = (position.last_price - position.avg_cost) * position.quantity
        assert position.unrealized is not None
        assert position.unrealized.quantize(D("0.01"), ROUND_HALF_UP) == exact.quantize(
            D("0.01"), ROUND_HALF_UP
        )
    print("\nreplay 1 outcomes:", dict(out), summary(book))
    await book.close()


async def test_restart_after_25_orders_keeps_everything_and_continues(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite"
    events = read_recording(FIXTURE)
    slots = order_slots(events)
    cut = sorted(slots)[ORDERS // 2 - 1]  # the 25th order is placed after this event
    clock = Clock(events[0].time)
    book, _store, trading, _ = await start(path, clock)
    out: Counter[str] = Counter()
    rng = random.Random(1)
    await play(book, trading, clock, events[: cut + 1], slots, rng, out)
    assert out["placed"] == ORDERS // 2
    before_state = book.account.state()
    before_matcher = book.live.snapshot()
    before_balances = book.balances()
    before = summary(book)
    await book.close()

    restart_ms = events[cut].time + 60_000
    clock2 = Clock(restart_ms)
    reopened, store2, trading2, _ = await start(path, clock2)
    assert reopened.account.state() == before_state
    assert reopened.live.snapshot() == before_matcher
    assert reopened.balances() == before_balances
    assert_money(reopened, store2)
    paused = [e for e in store2.events() if e.kind == "matching_paused"]
    assert len(paused) == 1
    gap_from, gap_to = (int(x) for x in paused[0].detail.split(" ")[1::2])
    # "from" is the last saved time (the last commit), so it is at or before the cut.
    assert events[0].time <= gap_from <= events[cut].time and gap_to == restart_ms
    print("gap from last save:", gap_from, "cut:", events[cut].time)

    await play(reopened, trading2, clock2, events[cut + 1 :], slots, rng, out, offset=cut + 1)
    assert out["placed"] == ORDERS
    assert_money(reopened, store2)
    print("\nrestart at 25:", before, "-> end:", summary(reopened), dict(out))
    await reopened.close()


async def test_a_failing_fill_write_leaves_memory_equal_to_disk(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite"
    events = read_recording(FIXTURE)
    clock = Clock(events[0].time)
    book, store, trading, _ = await start(path, clock, fail_on_fill=12)
    out: Counter[str] = Counter()
    await play(book, trading, clock, events, order_slots(events), random.Random(1), out)
    assert out["save failed"] >= 1, "the failure must have happened"
    assert store.fill_writes >= 12

    # Memory after the failure and the rest of the run must equal what is re-read from disk.
    disk = store.load()
    assert book.account.state() == disk.account
    assert [(b.wallet, b.asset, b.free, b.locked) for b in book.balances()] == [
        (r.wallet, r.asset, r.free, r.locked) for r in disk.balances
    ]
    assert_money(book, store)
    await book.close()

    reopened, store2, _, _ = await start(path, Clock(clock.now))
    assert reopened.account.state() == disk.account
    assert reopened.account.fills() == book.account.fills()
    assert reopened.account.open_orders() == book.account.open_orders()
    assert_money(reopened, store2)
    print("\nfailing fill write:", dict(out), summary(reopened))
    await reopened.close()


async def test_wallet_transfer_rules(tmp_path: Path) -> None:
    clock = Clock(1000)
    book, store, trading, wallets = await start(tmp_path / "db.sqlite", clock)
    await book.live.handle(book_event(1000, asks=[("100", "1")], bids=[("99", "1")]))
    await trading.place(
        PlaceArgs(
            SYMBOL, Side.BUY, OrderType.LIMIT, quantity=D("1"), price=D("95"), tif=TimeInForce.GTC
        )
    )
    before = [(b.wallet, b.asset, b.free, b.locked) for b in book.balances()]
    ledger_rows = len(store.ledger(None, 1_000_000, 0))

    cases = [
        (D("99950"), WalletKind.SPOT, WalletKind.FUTURES, "insufficient_balance"),
        (D("1"), WalletKind.SPOT, WalletKind.SPOT, None),
        (D("-1"), WalletKind.SPOT, WalletKind.FUTURES, None),
        (D("0"), WalletKind.SPOT, WalletKind.FUTURES, None),
    ]
    errors: list[tuple[str, str | None, str | None]] = []
    for amount, src, dst, code in cases:
        with pytest.raises(DomainError) as caught:
            await wallets.transfer("USDT", amount, src, dst)
        errors.append((str(amount), caught.value.info.code, caught.value.info.hint))
        if code is not None:
            assert caught.value.info.code == code
            assert caught.value.info.hint, "the error needs a hint"
    with pytest.raises(DomainError) as unknown:
        await wallets.transfer("FOO", D("1"), WalletKind.SPOT, WalletKind.FUTURES)
    errors.append(("FOO 1", unknown.value.info.code, unknown.value.info.hint))

    assert [(b.wallet, b.asset, b.free, b.locked) for b in book.balances()] == before
    assert len(store.ledger(None, 1_000_000, 0)) == ledger_rows
    assert_money(book, store)
    print("\ntransfer errors:", errors)
    await book.close()


async def test_top_up_and_reset_are_not_mcp_tools(tmp_path: Path) -> None:
    book, _, trading, wallets = await start(tmp_path / "db.sqlite", Clock(1000))
    trading_tools = TradingTools(trading, wallets)
    server = build_mcp_server(
        base_tools(tmp_path / "bt.sqlite", trading_tools), None, trading_tools
    )
    from mcp.shared.memory import create_connected_server_and_client_session

    async with create_connected_server_and_client_session(server) as client:
        names = {tool.name for tool in (await client.list_tools()).tools}
    assert not {n for n in names if any(w in n for w in ("top", "reset", "deposit"))}
    await book.close()


async def test_percent_buy_at_100_never_spends_more_than_the_free_quote(tmp_path: Path) -> None:
    for index, ask in enumerate(("100", "47081.46", "99999")):
        clock = Clock(1000)
        book, store, trading, _ = await start(tmp_path / f"db{index}.sqlite", clock)
        await book.live.handle(book_event(1000, asks=[(ask, "10")], bids=[(ask, "10")]))
        free_before = book.wallets.spot.balance("USDT").free
        await trading.place(PlaceArgs(SYMBOL, Side.BUY, OrderType.MARKET, percent=D("100")))
        assert book.wallets.spot.balance("USDT").free >= 0
        spent = free_before - book.wallets.spot.balance("USDT").free
        assert spent <= free_before
        assert_money(book, store)
        await book.close()

        clock = Clock(1000)
        book, store, trading, _ = await start(tmp_path / f"limit{index}.sqlite", clock)
        await book.live.handle(book_event(1000, asks=[(ask, "10")], bids=[(ask, "10")]))
        await trading.place(
            PlaceArgs(
                SYMBOL,
                Side.BUY,
                OrderType.LIMIT,
                percent=D("100"),
                price=D("95"),
                tif=TimeInForce.GTC,
            )
        )
        usdt = book.wallets.spot.balance("USDT")
        assert usdt.free >= 0
        assert usdt.free + usdt.locked <= INITIAL["USDT"]
        assert_money(book, store)
        await book.close()


async def test_percent_sell_at_100_leaves_only_sub_step_dust(tmp_path: Path) -> None:
    clock = Clock(1000)
    book, store, trading, _ = await start(tmp_path / "db.sqlite", clock)
    await book.live.handle(book_event(1000, asks=[("100", "10")], bids=[("99", "10")]))
    await trading.place(PlaceArgs(SYMBOL, Side.BUY, OrderType.MARKET, quantity=D("0.12345")))
    held = book.wallets.spot.balance("BTC").free
    assert held == D("2.12332655")  # 2 BTC from the start plus 0.12345 less the 0.1% fee in BTC
    (sell,) = await trading.place(PlaceArgs(SYMBOL, Side.SELL, OrderType.MARKET, percent=D("100")))
    assert sell.orig_qty == D("2.12332")
    assert sell.status is OrderStatus.FILLED
    dust = book.wallets.spot.balance("BTC").free
    assert D(0) < dust < STEP
    assert_money(book, store)
    await book.close()


def _lines_ok(name: str, text: str) -> None:
    assert len(text.splitlines()) <= 15, f"{name}: {len(text.splitlines())} lines"
    assert len(text) <= 1500, f"{name}: {len(text)} chars"


async def test_mcp_outputs_stay_within_15_lines_and_1500_chars(tmp_path: Path) -> None:
    book, _store, trading, wallets = await start(tmp_path / "db.sqlite", Clock(1000))
    trading_tools = TradingTools(trading, wallets)
    server = build_mcp_server(
        base_tools(tmp_path / "bt.sqlite", trading_tools), None, trading_tools
    )
    levels = [(str(100 + i), "1") for i in range(6)]
    bids = [(str(99 - i), "1") for i in range(6)]
    await book.live.handle(book_event(1000, asks=levels, bids=bids))
    for i in range(5):
        await book.live.handle(trade(1001 + i, str(100 + i), "0.1", tid=f"t{i}"))

    placed = await call(
        server, "place_order", {"symbol": SYMBOL, "side": "BUY", "type": "MARKET", "quote": "500"}
    )
    _lines_ok("place_order", text_of(placed))
    assert "FILLED" in text_of(placed)
    for i in range(20):
        if i % 2:
            args = {"symbol": SYMBOL, "side": "BUY", "type": "MARKET", "quantity": "0.001"}
        else:
            args = {
                "symbol": SYMBOL,
                "side": "BUY",
                "type": "LIMIT",
                "quantity": "0.001",
                "price": str(90 - i),
                "tif": "GTC",
            }
        await call(server, "place_order", args)
    _lines_ok("get_orders open", text_of(await call(server, "get_orders", {"status": "open"})))
    _lines_ok(
        "get_orders history", text_of(await call(server, "get_orders", {"status": "history"}))
    )
    _lines_ok("get_orders trades", text_of(await call(server, "get_orders", {"status": "trades"})))
    _lines_ok("get_positions", text_of(await call(server, "get_positions", {"market": "spot"})))
    _lines_ok("get_wallet", text_of(await call(server, "get_wallet", {"wallet": "spot"})))
    _lines_ok("get_market", text_of(await call(server, "get_market", {"symbol": SYMBOL})))
    await book.close()


async def test_a_restart_keeps_a_partial_fill_and_an_open_trailing_stop(tmp_path: Path) -> None:
    """The seeded replay has no partial or trailing order open at its cut (the 5-stop cap rejects
    most stops), so this one is built by hand around the same restart."""
    path = tmp_path / "db.sqlite"
    clock = Clock(1000)
    book, _, trading, _ = await start(path, clock)
    await book.live.handle(book_event(1000, asks=[("100", "1")], bids=[("99", "1")]))
    await trading.place(PlaceArgs(SYMBOL, Side.BUY, OrderType.MARKET, quantity=D("1")))
    (limit,) = await trading.place(
        PlaceArgs(
            SYMBOL, Side.BUY, OrderType.LIMIT, quantity=D("1"), price=D("95"), tif=TimeInForce.GTC
        )
    )
    (trail,) = await trading.place(
        PlaceArgs(
            SYMBOL,
            Side.SELL,
            OrderType.STOP_LOSS,
            quantity=D("0.5"),
            stop=D("105"),
            trailing_bips=500,
        )
    )
    clock.now = 1001
    await book.live.handle(trade(1001, "94", "0.4", tid="t1"))
    clock.now = 1002
    await book.live.handle(trade(1002, "110", "0.1", tid="t2"))
    assert limit.status is OrderStatus.PARTIALLY_FILLED and limit.executed_qty == D("0.4")
    state, matcher = book.account.state(), book.live.snapshot()
    await book.close()

    reopened, store2, trading2, _ = await start(path, Clock(1100))
    assert reopened.account.state() == state
    assert reopened.live.snapshot() == matcher
    assert_money(reopened, store2)
    assert trading2.fills_of(limit.order_id)[0].qty == D("0.4")
    # Restart and gap done: a book arrives, then a trade at 104 (below the peak level 104.5, so
    # the persisted peak 110 must still fire the trailing stop) and then a trade at 94.
    await reopened.live.handle(book_event(1101, asks=[("100", "1")], bids=[("99", "1")]))
    await reopened.live.handle(trade(1101, "104", "0.1", tid="t3"))
    assert reopened.account.order(trail.order_id).status is OrderStatus.FILLED
    assert trading2.fills_of(trail.order_id)[0].price == D("99")
    assert reopened.account.order(limit.order_id).status is OrderStatus.PARTIALLY_FILLED
    await reopened.live.handle(trade(1102, "94", "0.6", tid="t4"))
    assert reopened.account.order(limit.order_id).status is OrderStatus.FILLED
    assert_money(reopened, store2)
    await reopened.close()


async def test_get_positions_is_one_tool_answering_spot_and_backtests(tmp_path: Path) -> None:
    # Hand values: the test account starts with 2 BTC, so the spot answer lists that asset, the
    # symbol filter keeps BTCUSDT's base asset, and ETHUSDT (no ETH held) gets "no positions".
    book, _store, trading, wallets = await start(tmp_path / "db.sqlite", Clock(1000))
    trading_tools = TradingTools(trading, wallets)
    server = build_mcp_server(
        base_tools(tmp_path / "bt.sqlite", trading_tools), None, trading_tools
    )
    from mcp.shared.memory import create_connected_server_and_client_session

    async with create_connected_server_and_client_session(server) as client:
        listed = await client.list_tools()
    spot = await call(server, "get_positions", {"market": "spot"})
    btc = await call(server, "get_positions", {"market": "spot", "symbol": "BTCUSDT"})
    eth = await call(server, "get_positions", {"market": "spot", "symbol": "ETHUSDT"})
    both = await call(server, "get_positions", {"market": "spot", "run_id": "no-such-run"})
    neither = await call(server, "get_positions", {})
    await book.close()

    assert [t.name for t in listed.tools].count("get_positions") == 1
    assert spot.isError is False
    assert text_of(spot).startswith("BTC 2 qty")
    assert btc.isError is False
    assert text_of(btc).startswith("BTC 2 qty")
    assert text_of(eth) == "no positions"
    assert both.isError is True
    assert neither.isError is True
