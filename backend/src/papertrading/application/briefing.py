"""F30: the market briefing service. Gathers closed candles (wake timeframe, 1h, 4h, 1d) from the
exchange candles source, the latest book and the last 5 minutes of stream trades, the 24h ticker
and, when asked, the paper account; then builds the text with the domain module.

Candles are cached per symbol and timeframe by TickerService until the next close, so a warm
briefing makes no exchange call. Validation errors carry codes and hints."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING

from papertrading.application.ports import Ticker
from papertrading.application.runs import invalid_request
from papertrading.application.tickers import TIMEFRAME_MS
from papertrading.application.trading import PositionRow, Trading
from papertrading.application.wallets import WalletService
from papertrading.domain.agent.briefing import (
    DETAILS,
    AccountFacts,
    BalanceFact,
    Briefing,
    OrderFact,
    PositionFact,
    Stats24h,
    SymbolFacts,
    budget_chars,
    build_briefing_chars,
    build_detail_chars,
)
from papertrading.domain.agent.session_briefing import session_block
from papertrading.domain.exchange.wallet import WalletKind
from papertrading.domain.models import Candle, Order, OrderStatus

if TYPE_CHECKING:
    from papertrading.application.agents import AgentService

DEFAULT_MAX_TOKENS = 2_500
MIN_MAX_TOKENS = 300
MAX_MAX_TOKENS = 6_000
MAX_SYMBOLS = 3
CANDLE_LIMIT = 1_000
BOOK_WAIT_S = 3.0
TICKER_MAX_AGE_MS = 10_000
BOOK_LEVELS = 20
ORDER_LIMIT = 50
EXTRA_TIMEFRAMES = ("1h", "4h", "1d")
TIMEFRAMES = tuple(TIMEFRAME_MS)
_ZERO = Decimal("0")
_OPEN = (OrderStatus.NEW, OrderStatus.PARTIALLY_FILLED)


@dataclass(frozen=True, slots=True)
class BriefingResult:
    briefing: Briefing
    symbols: tuple[str, ...]
    timeframe: str

    def payload(self) -> dict[str, object]:
        """The text, its length, the cut sections and the structured values (same numbers)."""
        return {
            "text": self.briefing.text,
            "chars": len(self.briefing.text),
            "cut": list(self.briefing.cut),
            "timeframe": self.timeframe,
            "symbols": list(self.symbols),
            "as_of_ms": self.briefing.data.get("as_of_ms"),
            "sections": self.briefing.data.get("sections", []),
            "values": self.briefing.data.get("values", self.briefing.data),
        }


def _check_timeframe(timeframe: str) -> str:
    if timeframe not in TIMEFRAMES:
        raise invalid_request("timeframe", f"timeframe must be one of {', '.join(TIMEFRAMES)}")
    return timeframe


def _check_symbols(symbols: Sequence[str]) -> list[str]:
    cleaned = [s.strip().upper() for s in symbols if s.strip()]
    if not 1 <= len(cleaned) <= MAX_SYMBOLS:
        raise invalid_request("symbols", f"give 1 to {MAX_SYMBOLS} symbols, for example BTCUSDT")
    return list(dict.fromkeys(cleaned))


def _check_tokens(max_tokens: int) -> int:
    if not MIN_MAX_TOKENS <= max_tokens <= MAX_MAX_TOKENS:
        raise invalid_request(
            "max_tokens", f"max_tokens must be from {MIN_MAX_TOKENS} to {MAX_MAX_TOKENS}"
        )
    return max_tokens


def _stats(ticker: Ticker | None) -> Stats24h | None:
    if ticker is None:
        return None
    return Stats24h(
        last=ticker.last,
        change_pct=ticker.change_pct,
        high=ticker.high,
        low=ticker.low,
        quote_volume=ticker.quote_volume,
    )


def _position(rows: Sequence[PositionRow], asset: str) -> PositionFact | None:
    for row in rows:
        if row.asset == asset:
            return PositionFact(asset, row.quantity, row.avg_cost, row.unrealized)
    return None


def _order(order: Order) -> OrderFact:
    return OrderFact(
        order_id=order.order_id,
        side=order.side,
        type=str(order.type),
        quantity=order.orig_qty,
        price=order.price,
        stop=order.stop_price,
    )


class BriefingService:
    def __init__(
        self,
        trading: Trading,
        wallets: WalletService,
        clock: Callable[[], int],
        book_wait_s: float = BOOK_WAIT_S,
    ) -> None:
        self._trading = trading
        self._wallets = wallets
        self._clock = clock
        self._book_wait_s = book_wait_s

    async def close(self) -> None:
        await self._trading.release_watches()

    async def briefing(
        self,
        symbols: Sequence[str],
        timeframe: str = "15m",
        account: bool = True,
        detail: str | None = None,
        max_tokens: int = DEFAULT_MAX_TOKENS,
    ) -> BriefingResult:
        budget = _check_tokens(max_tokens)
        return await self._build(symbols, timeframe, account, detail, budget_chars(budget))

    async def _build(
        self,
        symbols: Sequence[str],
        timeframe: str,
        account: bool,
        detail: str | None,
        limit: int,
    ) -> BriefingResult:
        names = _check_symbols(symbols)
        frame = _check_timeframe(timeframe)
        if detail is not None and detail not in DETAILS:
            raise invalid_request("detail", f"detail must be one of {', '.join(DETAILS)}")
        for name in names:
            await self._trading.symbol_info(name)
        now = self._clock()
        tickers = await self._trading.tickers(names, TICKER_MAX_AGE_MS)
        facts = [await self._symbol(name, frame, now, tickers.get(name)) for name in names]
        acct = await self._account(facts) if account else None
        as_of = max(_last_close_ms(f, now) for f in facts)
        if detail is None:
            built = build_briefing_chars(as_of, facts, acct, limit)
        else:
            built = build_detail_chars(as_of, facts, detail, limit)
        return BriefingResult(built, tuple(names), frame)

    async def for_session(
        self,
        agents: "AgentService",
        agent_id: str,
        detail: str | None = None,
        max_tokens: int = DEFAULT_MAX_TOKENS,
    ) -> BriefingResult:
        """The session block (account, positions, limits, since the last wake, last decisions)
        followed by the market briefing of its symbols, all within the budget. The block shrinks
        first (see session_block); its account and limits lines are never cut. The market part
        gets the rest. Reading it is kept for the next decision's journal."""
        limit = budget_chars(_check_tokens(max_tokens))
        facts = await agents.facts(agent_id)
        block = session_block(facts, limit)
        room = limit - len(block) - 1
        data: dict[str, object] = {"session": agent_id, "wake": facts.wake}
        cut: tuple[str, ...] = ()
        text = block
        if room > 0:
            market = await self._build(facts.symbols, facts.timeframe, False, detail, room)
            if market.briefing.text:
                text = f"{block}\n{market.briefing.text}"
            cut = market.briefing.cut
            data = {**market.briefing.data, **data}
        if facts.status in ("running", "paused"):
            await agents.note_briefing(agent_id, text)
        built = Briefing(text, cut, data)
        return BriefingResult(built, facts.symbols, facts.timeframe)

    async def _symbol(
        self, symbol: str, frame: str, now: int, ticker: Ticker | None
    ) -> SymbolFacts:
        info = await self._trading.symbol_info(symbol)
        frames = tuple(dict.fromkeys((frame, *EXTRA_TIMEFRAMES)))
        candles = {
            tf: _closed(await self._trading.candles(symbol, tf, CANDLE_LIMIT), tf, now)
            for tf in frames
        }
        state = await self._trading.book_state(symbol, BOOK_LEVELS, self._book_wait_s, now)
        positions = await self._trading.positions()
        open_orders = await self._trading.orders("open", symbol, ORDER_LIMIT, 0)
        return SymbolFacts(
            symbol=symbol,
            base=info.base_asset,
            quote=info.quote_asset,
            tick=info.price_filter.tick_size,
            step=info.lot_size.step_size,
            wake=frame,
            candles=candles,
            last_price=state.last_price,
            stats=_stats(ticker),
            book=state.book,
            trades=state.trades,
            position=_position(positions, info.base_asset),
            orders=tuple(_order(o) for o in open_orders if o.status in _OPEN),
        )

    async def _account(self, facts: Sequence[SymbolFacts]) -> AccountFacts:
        balances: list[BalanceFact] = []
        equity = _ZERO
        for bal in await self._wallets.balances(WalletKind.SPOT):
            if bal.total <= _ZERO:
                continue
            value = _value(self._trading, bal.asset, bal.total)
            if value is not None:
                equity += value
            balances.append(BalanceFact(bal.asset, bal.free, bal.locked, value))
        balances.sort(key=lambda b: (-(b.value or _ZERO), b.asset))
        known = any(b.value is not None for b in balances)
        return AccountFacts(tuple(balances), equity if known else None)


def _value(trading: Trading, asset: str, quantity: Decimal) -> Decimal | None:
    price = trading.value_price(asset)
    return None if price is None else quantity * price


def _closed(candles: Sequence[Candle], timeframe: str, now: int) -> tuple[Candle, ...]:
    """Only candles that have closed by `now`; a forming candle never reaches the text."""
    step = TIMEFRAME_MS[timeframe]
    return tuple(c for c in candles if c.t + step <= now)


def _last_close_ms(facts: SymbolFacts, now: int) -> int:
    step = TIMEFRAME_MS[facts.wake]
    closed = [c.t + step for c in facts.candles.get(facts.wake, ())]
    return closed[-1] if closed else now
