"""F28 phase A live margin orders: the cross account's orders on the book stream, matched by
LiveMatchingService as FuturesMatching does for futures (F25). The matcher's account is
CrossOrders: each change is one margin journal step (MarginService.order_step), and an order's
lock comes from the margin wallet, after an auto-borrow of any shortfall."""

from collections.abc import Callable, Sequence
from decimal import Decimal

from papertrading.application.live_matching import LiveMatchingService
from papertrading.application.margin import CROSS, MarginService, encode_trails
from papertrading.application.ports import MarketStream, StreamState
from papertrading.domain.errors import order_not_found_error, shape_error
from papertrading.domain.exchange.account import Account
from papertrading.domain.exchange.book_matcher import MatcherState
from papertrading.domain.exchange.events import Event
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.margin import QUOTE
from papertrading.domain.exchange.margin_errors import MarginErrorCode, margin_error
from papertrading.domain.exchange.wallet import Wallet
from papertrading.domain.models import Fill, Order, OrderRequest

KEY = "M-cross"
_UNSUPPORTED = "OCO and OTO orders are not available for margin yet"


class CrossOrders:
    """The matching account of the cross account (a MatchingAccount). Reads come from the
    account's matcher; every change goes through the margin journal."""

    def __init__(self, service: MarginService) -> None:
        self._service = service

    def _account(self) -> Account | None:
        return self._service.orders_of(CROSS)

    def place(self, req: OrderRequest, ref_price: Decimal, now: int) -> Order:
        info = self._service.symbol_info(req.symbol)
        prices = self._service.price_snapshot(CROSS, (info.base_asset, QUOTE))
        args = {"request": req, "ref_price": ref_price, "now": now, "prices": prices}
        result: Order = self._service.order_step(CROSS, "place", args)
        return result

    def place_oco(
        self, above: OrderRequest, below: OrderRequest, ref_price: Decimal, now: int
    ) -> tuple[Order, Order]:
        raise shape_error("type", _UNSUPPORTED)

    def place_list(
        self, working: OrderRequest, pending: Sequence[OrderRequest], ref_price: Decimal, now: int
    ) -> tuple[Order, ...]:
        raise shape_error("type", _UNSUPPORTED)

    def take_activated(self) -> list[Order]:
        return []

    def set_bnb_price(self, price: Decimal | None) -> None:
        """Margin fees are never paid in BNB, so the price is not kept."""

    def cancel(self, order_id: int, now: int) -> Order:
        result: Order = self._service.order_step(
            CROSS, "cancel", {"order_id": order_id, "now": now}
        )
        return result

    def order(self, order_id: int) -> Order:
        account = self._account()
        if account is None:
            raise order_not_found_error(order_id)
        return account.order(order_id)

    def open_orders(self, symbol: str | None = None) -> list[Order]:
        account = self._account()
        return [] if account is None else account.open_orders(symbol)

    def history(self) -> list[Order]:
        account = self._account()
        return [] if account is None else account.history()

    def fills(self) -> list[Fill]:
        account = self._account()
        return [] if account is None else account.fills()

    def apply_fill(
        self, order_id: int, price: Decimal, qty: Decimal, is_maker: bool, now: int
    ) -> Fill:
        args = {"order_id": order_id, "price": price, "qty": qty, "is_maker": is_maker, "now": now}
        result: Fill = self._service.order_step(CROSS, "fill", args)
        return result

    def expire(self, order_id: int, now: int) -> Order:
        result: Order = self._service.order_step(
            CROSS, "expire", {"order_id": order_id, "now": now}
        )
        return result

    def mark_triggered(self, order_id: int, now: int) -> None:
        self._service.order_step(CROSS, "trigger", {"order_id": order_id, "now": now})

    def triggered_ids(self) -> frozenset[int]:
        return self._service.triggered_of(CROSS)

    def drain_events(self) -> list[Event]:
        return []


class MarginOrders:
    """Live margin orders: one matcher on the book stream, the cross account attached to it, and
    the placement that watches the symbol's book first (as the futures placement does)."""

    def __init__(
        self,
        service: MarginService,
        stream: Callable[[], MarketStream],
        clock: Callable[[], int],
    ) -> None:
        self._service = service
        self._stream = stream
        self._clock = clock
        self._account = CrossOrders(service)
        self._matching: LiveMatchingService | None = None

    @property
    def started(self) -> bool:
        return self._matching is not None

    async def start(self) -> None:
        """Build the matcher (once), attach the cross account and subscribe the books of its open
        orders, so matching carries on after a restart. Needs the margin service started."""
        if self._matching is not None:
            return
        symbols = self._service.symbol_map()
        placeholder = Account(Wallet(), symbols, FeeSchedule(), owner_id="margin")
        self._matching = LiveMatchingService(
            self._stream(), placeholder, symbols, clock=self._clock
        )
        self.attach()
        await self._matching.resume()

    async def close(self) -> None:
        if self._matching is not None:
            await self._matching.close()

    def attach(self) -> str:
        live = self._live()
        if KEY in live.attached():
            return KEY
        live.attach(KEY, self._account, self._save_trails)
        state = MatcherState(self._service.triggered_of(CROSS), self._service.trails_of(CROSS), {})
        live.restore_of(KEY, state)
        return KEY

    def _save_trails(self) -> None:
        """Journal the trailing peaks when a book or trade moved them."""
        trails = self._live().snapshot_of(KEY).trails
        if trails == self._service.trails_of(CROSS):
            return
        self._service.order_step(
            CROSS, "trails", {"trails": encode_trails(trails), "now": self._clock()}
        )

    async def place(self, req: OrderRequest) -> Order:
        """Place on the book stream. Without a book yet, the symbol is watched and its first book
        awaited, so a market order has a reference price; the watch is released after the call."""
        live = self._live()
        self._service.symbol_info(req.symbol)
        cold = live.status(req.symbol).state is StreamState.UNSUBSCRIBED
        await live.watch(req.symbol)
        try:
            if cold or live.latest_book(req.symbol) is None:
                await live.wait_for_fresh_book(req.symbol, self._clock())
            return await live.place_for(self.attach(), req)
        finally:
            await live.unwatch(req.symbol)
            await self._service.sync_watches()

    async def cancel(self, order_id: int) -> Order:
        return await self._live().cancel_for(self.attach(), order_id)

    def open_orders(self, symbol: str | None = None) -> list[Order]:
        return self._account.open_orders(symbol)

    def history(self, symbol: str | None = None) -> list[Order]:
        return [o for o in self._account.history() if symbol is None or o.symbol == symbol]

    def order(self, order_id: int) -> Order:
        return self._account.order(order_id)

    def _live(self) -> LiveMatchingService:
        if self._matching is None:
            raise margin_error(
                MarginErrorCode.LIVE_UNAVAILABLE,
                "Live margin orders are not running.",
                "the app starts them at its start; check the log for the error",
                None,
            )
        return self._matching
