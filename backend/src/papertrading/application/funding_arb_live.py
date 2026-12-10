"""F28 phase B: the funding arbitrage bot, live. The bot holds both legs itself, not through an
agent run: the spot long is a market buy on the paper account, on a sub-wallet reserved from the
spot wallet for the bot (owner key = bot id), and the futures short is a market sell on the
futures account of the same owner (funded from the futures wallet). The rules are those of
bots/funding_arb.py: entry at the entry spread, the short's liquidation closes the spot leg and
stops the bot, and a stop closes both legs and releases the funds. The bot's row is saved after
each step, so a restart brings back its legs."""

import asyncio
import contextlib
import logging
import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol

from papertrading.application.futures_live import FundingCharge
from papertrading.application.paper_book import PaperBook
from papertrading.application.ports import MarkUpdate
from papertrading.bots.funding_arb import (
    POSITIVE_CARRY,
    FundingArbSettings,
    bot_numbers,
    bounds_of,
    cumulative_rate,
    deployed_of,
    direction_of,
    entry_open,
    floor_to,
    history_rates,
    liquidation_price,
    size_position,
)
from papertrading.bots.params import FUNDING_ARB, BotParamsError, FieldError
from papertrading.domain.engine.settings import FundingPoint
from papertrading.domain.errors import DomainError, ErrorInfo, shape_error
from papertrading.domain.exchange.account import Account
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.exchange.wallet import Wallet
from papertrading.domain.models import OrderRequest, OrderType, Side

logger = logging.getLogger("papertrading.funding_arb")
FUNDING_WINDOW_MS = 3 * 86_400_000
POLL_S = 5.0
_ZERO = Decimal(0)
_HUNDRED = Decimal(100)

STATUS_WAITING = "waiting"
STATUS_OPEN = "open"
STATUS_KEPT = "kept"
STATUS_STOPPED = "stopped"
STATUS_LIQUIDATED = "liquidated"
_ACTIVE = (STATUS_WAITING, STATUS_OPEN, STATUS_KEPT)


class StoredBot(Protocol):
    @property
    def bot_id(self) -> str: ...

    @property
    def symbol(self) -> str: ...

    @property
    def status(self) -> str: ...

    @property
    def config(self) -> Mapping[str, Any]: ...

    @property
    def state(self) -> Mapping[str, Any]: ...

    @property
    def created(self) -> int: ...

    @property
    def updated(self) -> int: ...


class BotStore(Protocol):
    def save(
        self,
        bot_id: str,
        symbol: str,
        status: str,
        config: Mapping[str, Any],
        state: Mapping[str, Any],
        now: int,
    ) -> None: ...

    def load(self, bot_id: str) -> StoredBot | None: ...

    def active(self) -> Iterable[StoredBot]: ...


class SpotLeg(Protocol):
    def unit(self, kind: str, mutate: Callable[[], None], also: Callable[[], None]) -> None: ...

    def reserve(self, owner: str, asset: str, amount: Decimal) -> None: ...

    def attach(self, owner: str) -> None: ...

    def restore(self, owner: str, balances: Mapping[str, Decimal]) -> None: ...

    def balances(self, owner: str) -> dict[str, Decimal]: ...

    def release(self, owner: str) -> dict[str, Decimal]: ...

    async def price(self, symbol: str) -> Decimal | None: ...

    async def buy(self, owner: str, symbol: str, quantity: Decimal) -> Decimal: ...

    async def sell(self, owner: str, symbol: str, quantity: Decimal) -> Decimal: ...

    async def sell_all(self, owner: str, symbol: str) -> tuple[Decimal, Decimal]: ...


class ShortLeg(Protocol):
    def fund(self, owner: str, amount: Decimal) -> None: ...

    def set_leverage(self, owner: str, symbol: str, leverage: int) -> None: ...

    async def open_short(self, owner: str, symbol: str, quantity: Decimal) -> None: ...

    async def close_short(self, owner: str, symbol: str, quantity: Decimal) -> None: ...

    def has_position(self, owner: str, symbol: str) -> bool: ...

    def mark(self, symbol: str) -> Decimal | None: ...

    def fundings(self, owner: str) -> list[Decimal]: ...

    def release(self, owner: str) -> Decimal: ...

    def add_on_mark(self, hook: Callable[[MarkUpdate], None]) -> None: ...


class RateHistory(Protocol):
    async def funding(self, symbol: str, start: int, end: int) -> list[FundingPoint]: ...


class SymbolLookup(Protocol):
    async def symbol_info(self, symbol: str) -> SymbolInfo: ...


Clock = Callable[[], int]


@dataclass(slots=True)
class _Book:
    """The bot's own record of its legs: quantities, prices and the costs the numbers need."""

    quantity: Decimal = _ZERO
    entry_spot: Decimal = _ZERO
    entry_mark: Decimal = _ZERO
    cost: Decimal = _ZERO
    spot_sold: Decimal = _ZERO
    futures_realised: Decimal = _ZERO
    fees: Decimal = _ZERO
    liquidation: Decimal = _ZERO
    opened: int | None = None
    closed: int | None = None
    reason: str | None = None
    rate_3d: Decimal = _ZERO

    def to_json(self) -> dict[str, Any]:
        return {
            "quantity": str(self.quantity),
            "entry_spot": str(self.entry_spot),
            "entry_mark": str(self.entry_mark),
            "cost": str(self.cost),
            "spot_sold": str(self.spot_sold),
            "futures_realised": str(self.futures_realised),
            "fees": str(self.fees),
            "liquidation": str(self.liquidation),
            "opened": self.opened,
            "closed": self.closed,
            "reason": self.reason,
            "rate_3d": str(self.rate_3d),
        }

    @classmethod
    def from_json(cls, raw: Mapping[str, Any]) -> "_Book":
        def dec(name: str) -> Decimal:
            return Decimal(str(raw[name]))

        return cls(
            quantity=dec("quantity"),
            entry_spot=dec("entry_spot"),
            entry_mark=dec("entry_mark"),
            cost=dec("cost"),
            spot_sold=dec("spot_sold"),
            futures_realised=dec("futures_realised"),
            fees=dec("fees"),
            liquidation=dec("liquidation"),
            opened=None if raw["opened"] is None else int(raw["opened"]),
            closed=None if raw["closed"] is None else int(raw["closed"]),
            reason=None if raw["reason"] is None else str(raw["reason"]),
            rate_3d=dec("rate_3d"),
        )


@dataclass(slots=True)
class _Bot:
    bot_id: str
    symbol: str
    investment: Decimal
    leverage: int
    settings: FundingArbSettings
    status: str
    created: int
    book: _Book = field(default_factory=_Book)

    @property
    def owner(self) -> str:
        return self.bot_id


def _new_id() -> str:
    return "fa-" + uuid.uuid4().hex[:12]


class FundingArbLive:
    """The live bots. Start, stop and status are called by BotService (MCP and REST); the mark
    hook and the poll tick drive the entries and the liquidation check."""

    def __init__(
        self,
        store: BotStore,
        spot: SpotLeg,
        short: ShortLeg,
        rates: RateHistory,
        symbols: SymbolLookup,
        clock: Clock,
        new_id: Callable[[], str] = _new_id,
    ) -> None:
        self._store = store
        self._spot = spot
        self._short = short
        self._rates = rates
        self._symbols = symbols
        self._clock = clock
        self._new_id = new_id
        self._bots: dict[str, _Bot] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._started = False

    async def start(self) -> list[str]:
        """Restore the bots that hold a leg or wait to open one. A second call changes nothing."""
        if self._started:
            return []
        self._started = True
        self._short.add_on_mark(self._on_mark)
        restored: list[str] = []
        for record in list(self._store.active()):
            bot = _restore(record)
            self._bots[bot.bot_id] = bot
            self._spot.restore(bot.owner, _balances_of(record))
            restored.append(bot.bot_id)
            if bot.status == STATUS_OPEN and not self._short.has_position(bot.owner, bot.symbol):
                await self._liquidated(bot)
        return restored

    async def close(self) -> None:
        """Wait for the liquidations in flight; the legs stay as they are."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def tick(self) -> None:
        """Open the waiting bots whose entry spread has been reached, and settle a liquidation the
        mark hook did not see."""
        for bot in list(self._bots.values()):
            try:
                if bot.status == STATUS_WAITING:
                    await self._try_open(bot)
                elif bot.status == STATUS_OPEN and not self._short.has_position(
                    bot.owner, bot.symbol
                ):
                    await self._liquidated(bot)
            except DomainError:
                logger.exception("funding arbitrage bot %s could not open or settle", bot.bot_id)

    async def rate_3d(self, symbol: str) -> Decimal:
        """The 3-day cumulative funding rate of `symbol` now: it sets the direction."""
        now = self._clock()
        points = await self._rates.funding(symbol, now - FUNDING_WINDOW_MS, now)
        return cumulative_rate(history_rates(points, now))

    async def start_bot(
        self, symbol: str, investment: Decimal, leverage: int, settings: FundingArbSettings
    ) -> dict[str, Any]:
        """Reserve the investment from spot, then open both legs at the entry spread (or wait)."""
        rate = await self.rate_3d(symbol)
        now = self._clock()
        if direction_of(rate) != POSITIVE_CARRY:
            raise shape_error(
                "direction",
                "the 3-day funding rate is not positive; only Positive Carry runs live "
                "(Reverse Carry needs spot holdings and is not built yet)",
            )
        info = await self._symbols.symbol_info(symbol)
        _check_notional(investment, settings)
        bot = _Bot(self._new_id(), symbol, investment, leverage, settings, STATUS_WAITING, now)
        bot.book.rate_3d = rate
        self._bots[bot.bot_id] = bot
        try:
            self._spot.unit(
                "reserve",
                lambda: self._spot.reserve(bot.owner, info.quote_asset, investment),
                lambda: self._save(bot),
            )
        except Exception:
            self._bots.pop(bot.bot_id, None)
            raise
        self._spot.attach(bot.owner)
        await self._try_open(bot)
        return await self.status_of(bot)

    async def stop(self, bot_id: str, close: bool = True) -> dict[str, Any]:
        """End the bot. With `close`, both legs are closed and the funds released; without it the
        legs are kept as they are, the bot stops watching them, and the funds stay reserved."""
        bot = self._require(bot_id)
        if bot.status == STATUS_WAITING:
            self._release_spot(bot, STATUS_STOPPED, "stopped")
        elif bot.status == STATUS_OPEN and close:
            await self._close_legs(bot, STATUS_STOPPED, "stopped")
        elif bot.status == STATUS_OPEN:
            bot.status = STATUS_KEPT
            bot.book.reason = "stopped with the legs kept"
            self._save(bot)
        return await self.status_of(bot)

    async def status(self, bot_id: str) -> dict[str, Any] | None:
        bot = self._bots.get(bot_id)
        if bot is None:
            record = self._store.load(bot_id)
            if record is None:
                return None
            bot = _restore(record)
        return await self.status_of(bot)

    async def status_of(self, bot: _Bot) -> dict[str, Any]:
        """The bot numbers and the state: the book's prices and costs, the legs' funding, and the
        spot price and futures mark now (the book's entry prices once flat)."""
        book = bot.book
        fundings = self._short.fundings(bot.owner)
        funding = sum(fundings, _ZERO)
        mark = self._short.mark(bot.symbol) or book.entry_mark
        held = book.quantity
        spot_now = (await self._spot.price(bot.symbol) or book.entry_spot) if held > _ZERO else None
        spot_value = held * spot_now if spot_now is not None else _ZERO
        numbers = bot_numbers(
            funding_collected=funding,
            spot_pnl=book.spot_sold + spot_value - book.cost,
            futures_pnl=book.futures_realised + (book.entry_mark - mark) * held,
            fees=book.fees,
            rate_3d=book.rate_3d,
            runtime_ms=_runtime(book, self._clock()),
        )
        spot_price = spot_now if spot_now is not None else book.entry_spot
        return {
            "bot_id": bot.bot_id,
            "symbol": bot.symbol,
            "status": bot.status,
            "reason": book.reason,
            "investment": str(bot.investment),
            "leverage": bot.leverage,
            "quantity": str(book.quantity),
            "entry_spot": str(book.entry_spot),
            "entry_mark": str(book.entry_mark),
            "liquidation_price": str(book.liquidation) if book.quantity > _ZERO else None,
            "spot_notional": str(book.quantity * spot_price),
            "futures_notional": str(book.quantity * mark),
            "funding_collected": str(funding),
            "funding_periods": len(fundings),
            "bot_numbers": {
                "funding_collected": str(numbers.funding_collected),
                "basis_pnl": str(numbers.basis_pnl),
                "fees": str(numbers.fees),
                "net": str(numbers.net),
                "apr": str(numbers.apr),
                "runtime_ms": numbers.runtime_ms,
            },
        }

    # Entry, exit and liquidation.

    async def _try_open(self, bot: _Bot) -> bool:
        """Open both legs when the entry spread is reached. False while it is not."""
        if bot.status != STATUS_WAITING:
            return False
        spot_price = await self._spot.price(bot.symbol)
        mark = self._short.mark(bot.symbol)
        if spot_price is None or mark is None:
            return False
        if not entry_open(POSITIVE_CARRY, spot_price, mark, bot.settings.entry_spread):
            return False
        info = await self._symbols.symbol_info(bot.symbol)
        sizing = size_position(
            POSITIVE_CARRY,
            bot.investment,
            spot_price,
            info.lot_size.step_size,
            bot.settings.buffer_pct,
        )
        if sizing.quantity <= _ZERO:
            return False
        await self._open_legs(bot, info, mark, sizing.quantity)
        return True

    async def _open_legs(
        self, bot: _Bot, info: SymbolInfo, mark: Decimal, quantity: Decimal
    ) -> None:
        """Buy the spot first, then short exactly the floored fill. The spot residual above the
        floored fill is sold at once, so no unhedged leg remains. Every fee paid is booked."""
        base, step = info.base_asset, info.lot_size.step_size
        before = self._spot.balances(bot.owner).get(base, _ZERO)
        fill = await self._buy_spot(bot, quantity)
        filled = self._spot.balances(bot.owner).get(base, _ZERO) - before
        short_qty = floor_to(filled, step)
        book = bot.book
        book.entry_spot = fill
        book.entry_mark = mark
        book.cost = short_qty * fill
        book.fees += filled * fill * bot.settings.spot_taker
        if filled > short_qty:
            await self._sell_residual(bot, filled - short_qty)
        if short_qty <= _ZERO:
            self._release_spot(bot, STATUS_STOPPED, "no spot fill to hedge")
            return
        try:
            self._short.fund(bot.owner, short_qty * mark / Decimal(bot.leverage))
            self._short.set_leverage(bot.owner, bot.symbol, bot.leverage)
            await self._short.open_short(bot.owner, bot.symbol, short_qty)
        except DomainError as error:
            # One leg refused: the spot fill is sold back at once and the bot stops.
            sold, price = await self._spot.sell_all(bot.owner, bot.symbol)
            book.spot_sold += sold * price
            book.fees += sold * price * bot.settings.spot_taker
            self._release_futures_quietly(bot)
            self._release_spot(bot, STATUS_STOPPED, f"short refused: {error.info.code}")
            raise
        book.quantity = short_qty
        book.fees += short_qty * mark * bot.settings.futures_taker
        book.liquidation = liquidation_price(mark, bot.settings)
        book.opened = self._clock()
        bot.status = STATUS_OPEN
        self._save(bot)

    async def _sell_residual(self, bot: _Bot, quantity: Decimal) -> None:
        """Sell the part of the spot fill that is not hedged. It is outside the hedged cost basis,
        so only its fee is booked."""
        price = await self._spot.sell(bot.owner, bot.symbol, quantity)
        bot.book.fees += quantity * price * bot.settings.spot_taker

    async def _buy_spot(self, bot: _Bot, quantity: Decimal) -> Decimal:
        try:
            return await self._spot.buy(bot.owner, bot.symbol, quantity)
        except DomainError as error:
            self._release_spot(bot, STATUS_STOPPED, f"spot refused: {error.info.code}")
            raise

    async def _liquidated(self, bot: _Bot) -> None:
        """The short was liquidated: the spot leg is sold and the bot stops."""
        if bot.status != STATUS_OPEN:
            return
        book = bot.book
        realised = (book.entry_mark - book.liquidation) * book.quantity
        book.futures_realised += realised
        sold, price = await self._spot.sell_all(bot.owner, bot.symbol)
        book.spot_sold += sold * price
        book.fees += sold * price * bot.settings.spot_taker
        book.quantity = _ZERO
        self._release_futures_quietly(bot)
        self._release_spot(bot, STATUS_LIQUIDATED, "liquidated: the short was closed")

    async def _close_legs(self, bot: _Bot, status: str, reason: str) -> None:
        book = bot.book
        mark = self._short.mark(bot.symbol) or book.entry_mark
        qty = book.quantity
        if qty > _ZERO and self._short.has_position(bot.owner, bot.symbol):
            await self._short.close_short(bot.owner, bot.symbol, qty)
            book.futures_realised += (book.entry_mark - mark) * qty
            book.fees += qty * mark * bot.settings.futures_taker
        if qty > _ZERO:
            sold, price = await self._spot.sell_all(bot.owner, bot.symbol)
            book.spot_sold += sold * price
            book.fees += sold * price * bot.settings.spot_taker
        book.quantity = _ZERO
        self._release_futures_quietly(bot)
        self._release_spot(bot, status, reason)

    def _release_spot(self, bot: _Bot, status: str, reason: str) -> None:
        """Return the sub-wallet to spot and save the bot as finished."""
        bot.status = status
        bot.book.reason = reason
        bot.book.closed = self._clock()

        def mutate() -> None:
            self._spot.release(bot.owner)

        # The reservation is gone after the release, so the saved state holds no balances.
        self._spot.unit("release", mutate, lambda: self._save(bot, {}))

    def _release_futures_quietly(self, bot: _Bot) -> None:
        with contextlib.suppress(DomainError):
            self._short.release(bot.owner)

    def _on_mark(self, update: MarkUpdate) -> None:
        for bot in self._bots.values():
            if bot.status != STATUS_OPEN or bot.symbol != update.symbol:
                continue
            if not self._short.has_position(bot.owner, bot.symbol):
                self._spawn(self._liquidated(bot))

    def _spawn(self, coro: Awaitable[None]) -> None:
        task: asyncio.Task[None] = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _require(self, bot_id: str) -> _Bot:
        bot = self._bots.get(bot_id)
        if bot is None:
            raise DomainError(
                ErrorInfo(
                    code="bot_not_found",
                    message=f"No funding arbitrage bot {bot_id}.",
                    hint="use the bot id returned by start_bot",
                    location="bot_id",
                )
            )
        return bot

    def _save(self, bot: _Bot, balances: Mapping[str, Decimal] | None = None) -> None:
        config = {
            "investment": str(bot.investment),
            "leverage": bot.leverage,
            "buffer_pct": str(bot.settings.buffer_pct),
            "entry_spread": str(bot.settings.entry_spread),
            "exit_spread": str(bot.settings.exit_spread),
            "spot_taker": str(bot.settings.spot_taker),
            "futures_taker": str(bot.settings.futures_taker),
            "created": bot.created,
        }
        if balances is None:
            balances = self._spot.balances(bot.owner)
        state = {"book": bot.book.to_json(), "balances": _encode(balances)}
        self._store.save(bot.bot_id, bot.symbol, bot.status, config, state, self._clock())


def _check_notional(investment: Decimal, settings: FundingArbSettings) -> None:
    """Refuse a start whose deployed USDT is outside the notional limits (field: investment)."""
    deployed = deployed_of(investment, settings.buffer_pct)
    minimum, maximum = bounds_of(settings)
    if deployed < minimum:
        message = f"deploys {deployed} USDT, below the notional minimum of {minimum} USDT"
    elif deployed > maximum:
        message = f"deploys {deployed} USDT, above the notional maximum of {maximum} USDT"
    else:
        return
    raise BotParamsError(
        FUNDING_ARB,
        [FieldError("investment", message, "change the investment or the buffer")],
    )


def _runtime(book: _Book, now: int) -> int:
    if book.opened is None:
        return 0
    return (book.closed or now) - book.opened


def _encode(balances: Mapping[str, Decimal]) -> dict[str, str]:
    return {asset: str(amount) for asset, amount in balances.items()}


def _balances_of(record: StoredBot) -> dict[str, Decimal]:
    raw = record.state.get("balances", {})
    return {asset: Decimal(str(amount)) for asset, amount in raw.items()}


def _restore(record: StoredBot) -> _Bot:
    config = record.config
    settings = FundingArbSettings(
        buffer_pct=Decimal(str(config["buffer_pct"])),
        leverage=int(config["leverage"]),
        entry_spread=Decimal(str(config["entry_spread"])),
        exit_spread=Decimal(str(config["exit_spread"])),
        spot_taker=Decimal(str(config["spot_taker"])),
        futures_taker=Decimal(str(config["futures_taker"])),
    )
    return _Bot(
        bot_id=record.bot_id,
        symbol=record.symbol,
        investment=Decimal(str(config["investment"])),
        leverage=int(config["leverage"]),
        settings=settings,
        status=record.status,
        created=int(config["created"]),
        book=_Book.from_json(record.state["book"]),
    )


class PaperSpotLeg:
    """The spot leg on the paper account: one reserved sub-wallet per bot, matched on the live
    book as an account of its own (owner key = bot id)."""

    def __init__(self, paper: PaperBook, clock: Clock) -> None:
        self._paper = paper
        self._clock = clock

    def unit(self, kind: str, mutate: Callable[[], None], also: Callable[[], None]) -> None:
        self._paper.write(kind, mutate, also=also)

    def reserve(self, owner: str, asset: str, amount: Decimal) -> None:
        self._paper.wallets.reserve(owner, {asset: amount})

    def attach(self, owner: str) -> None:
        live = self._paper.live
        if owner in live.attached():
            return
        wallet = self._paper.wallets.reserved(owner)
        account = Account(wallet, self._paper.symbols, FeeSchedule(), owner_id=owner)
        live.attach(owner, account, self._paper.persist)

    def restore(self, owner: str, balances: Mapping[str, Decimal]) -> None:
        self._paper.wallets.adopt(owner, Wallet(balances))
        self.attach(owner)

    def balances(self, owner: str) -> dict[str, Decimal]:
        wallet = self._paper.wallets.reserved(owner)
        return {b.asset: b.free for b in wallet.balances()}

    def release(self, owner: str) -> dict[str, Decimal]:
        self._paper.live.detach(owner)
        return self._paper.wallets.release(owner)

    async def price(self, symbol: str) -> Decimal | None:
        live = self._paper.live
        watching = live.latest_book(symbol) is None
        if watching:
            await live.watch(symbol)
            await live.wait_for_book(symbol)
        try:
            book = live.latest_book(symbol)
            if book is not None and book.bids and book.asks:
                return (book.bids[0][0] + book.asks[0][0]) / Decimal(2)
            return live.last_price(symbol)
        finally:
            if watching:
                await live.unwatch(symbol)

    async def buy(self, owner: str, symbol: str, quantity: Decimal) -> Decimal:
        req = OrderRequest(symbol=symbol, side=Side.BUY, type=OrderType.MARKET, quantity=quantity)
        return await self._fill_price(owner, symbol, req)

    async def sell(self, owner: str, symbol: str, quantity: Decimal) -> Decimal:
        req = OrderRequest(symbol=symbol, side=Side.SELL, type=OrderType.MARKET, quantity=quantity)
        return await self._fill_price(owner, symbol, req)

    async def sell_all(self, owner: str, symbol: str) -> tuple[Decimal, Decimal]:
        info = self._paper.symbols[symbol]
        held = self.balances(owner).get(info.base_asset, _ZERO)
        quantity = floor_to(held, info.lot_size.step_size)
        if quantity <= _ZERO:
            return _ZERO, await self.price(symbol) or _ZERO
        req = OrderRequest(symbol=symbol, side=Side.SELL, type=OrderType.MARKET, quantity=quantity)
        price = await self._fill_price(owner, symbol, req)
        return quantity, price

    async def _fill_price(self, owner: str, symbol: str, req: OrderRequest) -> Decimal:
        live = self._paper.live
        watching = live.latest_book(symbol) is None
        if watching:
            await live.watch(symbol)
        try:
            if live.latest_book(symbol) is None:
                await live.wait_for_fresh_book(symbol, self._clock())
            order = await live.place_for(owner, req)
        finally:
            if watching:
                await live.unwatch(symbol)
        if order.executed_qty > _ZERO:
            return order.cummulative_quote_qty / order.executed_qty
        return await self.price(symbol) or _ZERO


class FuturesShortLeg:
    """The futures leg on FuturesLive: the bot's owner key is its bot id."""

    def __init__(self, futures: Any) -> None:
        self._futures = futures

    @property
    def _service(self) -> Any:
        return self._futures.service

    def fund(self, owner: str, amount: Decimal) -> None:
        self._service.fund(owner, amount)

    def set_leverage(self, owner: str, symbol: str, leverage: int) -> None:
        self._service.set_leverage(owner, symbol, leverage)

    async def open_short(self, owner: str, symbol: str, quantity: Decimal) -> None:
        req = OrderRequest(symbol=symbol, side=Side.SELL, type=OrderType.MARKET, quantity=quantity)
        await self._service.place(owner, req)

    async def close_short(self, owner: str, symbol: str, quantity: Decimal) -> None:
        req = OrderRequest(
            symbol=symbol,
            side=Side.BUY,
            type=OrderType.MARKET,
            quantity=quantity,
            reduce_only=True,
        )
        await self._service.place(owner, req)

    def has_position(self, owner: str, symbol: str) -> bool:
        return any(p.symbol == symbol for p in self._service.account(owner).positions())

    def mark(self, symbol: str) -> Decimal | None:
        return self._service.mark(symbol)

    def fundings(self, owner: str) -> list[Decimal]:
        charges: list[FundingCharge] = self._service.fundings(owner)
        return [charge.amount for charge in charges]

    def release(self, owner: str) -> Decimal:
        return self._service.release(owner)

    def add_on_mark(self, hook: Callable[[MarkUpdate], None]) -> None:
        self._service.add_on_mark(hook)


class MarketRates:
    """The funding rates of a symbol from the stored market data (downloaded when missing)."""

    def __init__(self, market: Any) -> None:
        self._market = market

    async def funding(self, symbol: str, start: int, end: int) -> list[FundingPoint]:
        await self._market.download_funding(symbol, start, end)
        points, _ = self._market.load_funding(symbol, start, end)
        return list(points)


__all__ = [
    "FUNDING_WINDOW_MS",
    "POLL_S",
    "FundingArbLive",
    "FuturesShortLeg",
    "MarketRates",
    "PaperSpotLeg",
]
