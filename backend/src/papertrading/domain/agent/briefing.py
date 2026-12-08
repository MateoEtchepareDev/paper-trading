"""The market briefing text (agent-mode section 5): sections, number formatting, the token budget
and the cuts. Pure: the caller passes closed candles, the book, recent trades and the account, and
the reference time. The same inputs give byte-identical text."""

import itertools
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal

from papertrading.domain.agent import indicators
from papertrading.domain.exchange.book import OrderBook, PublicTrade
from papertrading.domain.models import Candle, Side

CHARS_PER_TOKEN = 3.6
LAST_CLOSES = 12
VOLUME_PERIOD = 20
TRADE_WINDOW_MS = 5 * 60_000
WALL_MULTIPLE = 3
WALL_RANGE = Decimal("0.01")
DETAIL_CANDLES = 48
DETAIL_BOOK_LEVELS = 10
DETAIL_TRADES = 20
TREND_TIMEFRAMES = ("1h", "4h", "1d")
DETAILS = ("candles", "book", "trades", "orders")
CUT_ORDER = ("orders", "levels", "closes", "volume", "momentum", "book")
CUT_LABELS = {
    "orders": "open orders",
    "levels": "levels",
    "closes": "last closes",
    "volume": "volume",
    "momentum": "momentum",
    "book": "book",
}
_ZERO = Decimal("0")
_HUNDRED = Decimal("100")


@dataclass(frozen=True, slots=True)
class Stats24h:
    last: Decimal
    change_pct: Decimal | None
    high: Decimal | None
    low: Decimal | None
    quote_volume: Decimal | None


@dataclass(frozen=True, slots=True)
class PositionFact:
    asset: str
    quantity: Decimal
    avg_cost: Decimal | None
    unrealized: Decimal | None


@dataclass(frozen=True, slots=True)
class OrderFact:
    order_id: int
    side: Side
    type: str
    quantity: Decimal
    price: Decimal | None
    stop: Decimal | None


@dataclass(frozen=True, slots=True)
class SymbolFacts:
    symbol: str
    base: str
    quote: str
    tick: Decimal
    step: Decimal
    wake: str
    candles: Mapping[str, Sequence[Candle]]
    last_price: Decimal | None
    stats: Stats24h | None
    book: OrderBook | None
    trades: Sequence[PublicTrade]
    position: PositionFact | None = None
    orders: Sequence[OrderFact] = ()


@dataclass(frozen=True, slots=True)
class BalanceFact:
    asset: str
    free: Decimal
    locked: Decimal
    value: Decimal | None


@dataclass(frozen=True, slots=True)
class AccountFacts:
    balances: Sequence[BalanceFact]
    equity: Decimal | None


@dataclass(frozen=True, slots=True)
class Section:
    kind: str
    lines: tuple[str, ...]
    data: dict[str, object] = field(default_factory=dict[str, object])


@dataclass(frozen=True, slots=True)
class Briefing:
    text: str
    cut: tuple[str, ...]
    data: dict[str, object]


def budget_chars(max_tokens: int) -> int:
    return int(max_tokens * CHARS_PER_TOKEN)


def utc_minute(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%d %H:%M UTC")


def to_tick(value: Decimal, tick: Decimal) -> Decimal:
    if tick <= _ZERO:
        return value
    return (value / tick).quantize(Decimal(1), rounding=ROUND_HALF_UP) * tick


def _places(step: Decimal) -> int:
    exponent = step.normalize().as_tuple().exponent
    return max(0, -exponent) if isinstance(exponent, int) else 0


def fmt_price(value: Decimal, tick: Decimal) -> str:
    return f"{to_tick(value, tick):,.{_places(tick)}f}"


def fmt_qty(value: Decimal, step: Decimal) -> str:
    return f"{to_tick(value, step):,.{_places(step)}f}" if step > _ZERO else f"{value:,f}"


def _amount(value: Decimal) -> str:
    text = f"{value:,.8f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _dec(value: float) -> Decimal:
    return Decimal(repr(value))


def _pct(value: Decimal | None, signed: bool = True) -> str:
    if value is None:
        return "n/a"
    return f"{value:+.2f}%" if signed else f"{value:.2f}%"


def _ind(value: float | None, digits: int = 1) -> str:
    return "n/a" if value is None else f"{value:.{digits}f}"


def _market(f: SymbolFacts) -> Section:
    stats = f.stats
    last = f.last_price if f.last_price is not None else (stats.last if stats else None)
    last_text = "n/a" if last is None else fmt_price(last, f.tick)
    if stats is None:
        rest = "24h n/a"
        data: dict[str, object] = {"last": last_text}
    else:
        rng = (
            "range n/a"
            if stats.high is None or stats.low is None
            else f"range {fmt_price(stats.low, f.tick)}-{fmt_price(stats.high, f.tick)}"
        )
        volume = "n/a" if stats.quote_volume is None else f"{stats.quote_volume:,.0f}"
        rest = f"24h {_pct(stats.change_pct)}  {rng}  vol 24h {volume} {f.quote}"
        data = {
            "last": last_text,
            "change_24h_pct": _pct(stats.change_pct, signed=False),
            "quote_volume": volume,
        }
    line = f"{f.symbol}  last {last_text}  {rest}"
    return Section("market", (line,), data)


def _trends(f: SymbolFacts) -> Section:
    parts: list[str] = []
    data: dict[str, object] = {}
    for tf in dict.fromkeys((f.wake, *TREND_TIMEFRAMES)):
        closes = [c.c for c in f.candles.get(tf, ())]
        value = (
            indicators.trend(indicators.ema(closes, 20), indicators.ema(closes, 50), closes[-1])
            if closes
            else None
        )
        label = value or "n/a"
        parts.append(f"{tf} {label}")
        data[tf] = label
    ema_frames = tuple(dict.fromkeys((f.wake, "1h")))
    positions = {tf: _ema200_position(f, tf) for tf in ema_frames}
    data["vs_ema200"] = dict(positions)
    line = (
        "Trend    "
        + "  ".join(parts)
        + "  vs EMA200: "
        + ", ".join(f"{tf} {text}" for tf, text in positions.items())
    )
    return Section("trend", (line,), data)


def _ema200_position(f: SymbolFacts, tf: str) -> str:
    """Where the last close sits against EMA200: above, below or n/a (short history)."""
    closes = [c.c for c in f.candles.get(tf, ())]
    level = indicators.ema(closes, 200)
    if level is None or not closes:
        return "n/a"
    gap = (closes[-1] / level - 1.0) * 100.0
    side = "above" if closes[-1] > level else "below"
    return f"{side} ({gap:+.1f}%)"


def _momentum(f: SymbolFacts) -> Section:
    parts: list[str] = []
    data: dict[str, object] = {}
    rsi_parts: list[str] = []
    for tf in dict.fromkeys((f.wake, "1h")):
        closes = [c.c for c in f.candles.get(tf, ())]
        rsi = indicators.rsi(closes, 14)
        rsi_parts.append(f"{tf} {_ind(rsi)}")
        data[f"rsi14_{tf}"] = _ind(rsi)
    parts.append("RSI14 " + ", ".join(rsi_parts))
    hour = f.candles.get("1h", ())
    closes = [c.c for c in hour]
    macd = indicators.macd(closes)
    if macd is None:
        parts.append("MACD 1h n/a")
        data["macd_1h"] = "n/a"
    else:
        before = indicators.macd_histogram_before_last(closes)
        direction = (
            "n/a" if before is None else ("rising" if macd.histogram > before else "falling")
        )
        parts.append(
            f"MACD 1h line {macd.line:+.2f} signal {macd.signal:+.2f} "
            f"hist {macd.histogram:+.2f} {direction}"
        )
        data["macd_1h"] = {
            "line": f"{macd.line:+.2f}",
            "signal": f"{macd.signal:+.2f}",
            "histogram": f"{macd.histogram:+.2f}",
            "direction": direction,
        }
    atr = indicators.atr(hour, 14)
    if atr is None or not hour:
        parts.append("ATR14 1h n/a")
        data["atr14_1h"] = "n/a"
    else:
        pct = atr / hour[-1].c * 100.0
        parts.append(f"ATR14 1h {atr:.1f} ({pct:.2f}%)")
        data["atr14_1h"] = {"value": f"{atr:.1f}", "pct": f"{pct:.2f}%"}
    return Section("momentum", ("Momentum " + " | ".join(parts),), data)


def _volume(f: SymbolFacts) -> Section:
    wake = f.candles.get(f.wake, ())
    ratio = indicators.volume_ratio([c.v for c in wake], VOLUME_PERIOD)
    ratio_text = "n/a" if ratio is None else f"{ratio:.1f}x"
    buys = sum((t.qty for t in f.trades if t.taker_side is Side.BUY), _ZERO)
    total = sum((t.qty for t in f.trades), _ZERO)
    share = "n/a" if total == _ZERO else f"{buys / total * _HUNDRED:.0f}%"
    line = (
        f"Volume   last {f.wake} {ratio_text} its {VOLUME_PERIOD}-candle average | "
        f"taker buys {share} of last 5 min"
    )
    return Section("volume", (line,), {"ratio": ratio_text, "taker_buy_share_5m": share})


def _spread_line(book: OrderBook) -> tuple[str, dict[str, object]]:
    bid, ask = book.best_bid(), book.best_ask()
    if bid is None or ask is None:
        return "spread n/a", {"spread": "n/a"}
    spread = ask - bid
    mid = (ask + bid) / 2
    pct = spread / mid * _HUNDRED
    return f"spread {spread:f} ({pct:.2f}%)", {"spread": f"{spread:f}", "spread_pct": f"{pct:.2f}%"}


def _wall(
    side: str,
    levels: Sequence[tuple[Decimal, Decimal]],
    mid: Decimal,
    f: SymbolFacts,
) -> str | None:
    if not levels:
        return None
    median = statistics.median(qty for _, qty in levels)
    if side == "bid":
        near = [lv for lv in levels if lv[0] >= mid * (1 - WALL_RANGE)]
    else:
        near = [lv for lv in levels if lv[0] <= mid * (1 + WALL_RANGE)]
    if not near:
        return None
    price, qty = max(near, key=lambda lv: lv[1])
    if qty < median * WALL_MULTIPLE:
        return None
    return f"{side} {fmt_price(price, f.tick)} x {fmt_qty(qty, f.step)} {f.base}"


def _ratio_word(ratio: Decimal) -> str:
    if ratio > 1:
        return "more bids"
    if ratio < 1:
        return "more asks"
    return "balanced"


def _book(f: SymbolFacts) -> Section:
    book = f.book
    if book is None:
        return Section("book", ("Book     not available yet",), {"status": "not available yet"})
    spread_text, spread_data = _spread_line(book)
    top_bids, top_asks = book.bids[:10], book.asks[:10]
    bid_qty, ask_qty = sum((q for _, q in top_bids), _ZERO), sum((q for _, q in top_asks), _ZERO)
    thin = _is_thin(book, bid_qty, ask_qty)
    if thin:
        ratio_text, word = "not shown", "thin"
        walls_text = "not shown"
        ratio_part = f"book: thin ({len(book.bids)} bids, {len(book.asks)} asks), ratio not shown"
        data: dict[str, object] = {
            **spread_data,
            "thin": True,
            "levels": [len(book.bids), len(book.asks)],
            "bids_asks_ratio_top10": ratio_text,
            "walls": walls_text,
        }
        return Section("book", (f"Book     {spread_text} | {ratio_part}",), data)
    if bid_qty == _ZERO or ask_qty == _ZERO:
        ratio_text, word = "n/a", "n/a"
    else:
        ratio = bid_qty / ask_qty
        ratio_text, word = f"{ratio:.2f}", _ratio_word(ratio)
    bid, ask = book.best_bid(), book.best_ask()
    walls: list[str] = []
    if bid is not None and ask is not None:
        mid = (bid + ask) / 2
        for side, levels in (("bid", book.bids), ("ask", book.asks)):
            wall = _wall(side, levels, mid, f)
            if wall is not None:
                walls.append(wall)
    walls_text = ", ".join(walls) if walls else "none"
    line = f"Book     {spread_text} | bids/asks top 10: {ratio_text} ({word}) | walls: {walls_text}"
    data = {
        **spread_data,
        "thin": False,
        "bids_asks_ratio_top10": ratio_text,
        "walls": walls_text,
    }
    return Section("book", (line,), data)


THIN_SIDE_LEVELS = 10
THIN_RATIO = Decimal("0.01")


def _is_thin(book: OrderBook, bid_qty: Decimal, ask_qty: Decimal) -> bool:
    """A partial book: a side with fewer than 10 levels, or one side's top-10 quantity under 1%
    of the other side's. A ratio from such a book says nothing, so it is not shown."""
    if len(book.bids) < THIN_SIDE_LEVELS or len(book.asks) < THIN_SIDE_LEVELS:
        return True
    if bid_qty == _ZERO or ask_qty == _ZERO:
        return True
    return bid_qty < ask_qty * THIN_RATIO or ask_qty < bid_qty * THIN_RATIO


def _closes(f: SymbolFacts) -> Section:
    closes = [c.c for c in f.candles.get(f.wake, ())]
    window = closes[-(LAST_CLOSES + 1) :]
    changes = [(b - a) / a * 100.0 for a, b in itertools.pairwise(window) if a]
    text = " ".join(f"{round(x, 1) + 0.0:+.1f}" for x in changes) or "n/a"
    line = f"Last {len(changes)} x {f.wake} closes (% vs previous): {text}"
    return Section("closes", (line,), {"pct": [round(x, 1) for x in changes]})


def _levels(f: SymbolFacts) -> Section:
    daily = f.candles.get("1d", ())
    found = indicators.levels(daily)
    if found is None:
        return Section("levels", ("Levels   n/a",), {"status": "n/a"})

    def p(value: float) -> str:
        return fmt_price(_dec(value), f.tick)

    line = (
        f"Levels   prior day high {p(found.prior_day_high)}  low {p(found.prior_day_low)} | "
        f"7-day high {p(found.week_high)}  low {p(found.week_low)}"
    )
    data: dict[str, object] = {
        "prior_day_high": p(found.prior_day_high),
        "prior_day_low": p(found.prior_day_low),
        "week_high": p(found.week_high),
        "week_low": p(found.week_low),
    }
    return Section("levels", (line,), data)


def _position_text(f: SymbolFacts) -> str:
    pos = f.position
    if pos is None or pos.quantity <= _ZERO:
        return f"Position {f.base} flat"
    avg = "n/a" if pos.avg_cost is None else fmt_price(pos.avg_cost, f.tick)
    pnl = "n/a" if pos.unrealized is None else f"{pos.unrealized:+,.2f} {f.quote}"
    return f"Position {f.base} {fmt_qty(pos.quantity, f.step)} avg {avg} | unrealised {pnl}"


def _account(account: AccountFacts | None, symbols: Sequence[SymbolFacts]) -> Section:
    if account is None:
        return Section("account", (), {})
    parts: list[str] = []
    for bal in account.balances:
        value = "n/a" if bal.value is None else f"{bal.value:,.2f} USDT"
        parts.append(f"{bal.asset} {_amount(bal.free)} free ({value})")
    equity = "n/a" if account.equity is None else f"{account.equity:,.2f} USDT"
    head = " | ".join(parts) if parts else "no balances"
    lines = [f"Account  {head}; equity {equity}"]
    lines += [_position_text(f) for f in symbols]
    data: dict[str, object] = {
        "balances": {
            bal.asset: {"free": _amount(bal.free), "locked": _amount(bal.locked)}
            for bal in account.balances
        },
        "equity": equity,
        "positions": {f.symbol: _position_text(f) for f in symbols},
    }
    return Section("account", tuple(lines), data)


def _order_text(order: OrderFact, f: SymbolFacts) -> str:
    side = order.side.value
    qty = fmt_qty(order.quantity, f.step)
    if order.price is not None:
        at = f"@ {fmt_price(order.price, f.tick)}"
    elif order.stop is not None:
        at = f"stop {fmt_price(order.stop, f.tick)}"
    else:
        at = "@ market"
    return f"#{order.order_id} {side} {order.type} {qty} {at}"


def _orders(f: SymbolFacts) -> Section:
    texts = [_order_text(o, f) for o in f.orders]
    if not texts:
        return Section("orders", (f"Orders   {f.symbol} none open",), {"open": []})
    line = f"Orders   {f.symbol} {len(texts)} open: " + "; ".join(texts)
    return Section("orders", (line,), {"open": texts})


def _header(as_of: int, wake: str, symbols: Sequence[str]) -> Section:
    line = f"BRIEFING {utc_minute(as_of)}  {wake} candles, closed; book {', '.join(symbols)}"
    return Section("header", (line,), {"as_of_ms": as_of, "timeframe": wake})


def _symbol_sections(f: SymbolFacts) -> list[Section]:
    return [
        _market(f),
        _trends(f),
        _momentum(f),
        _volume(f),
        _book(f),
        _closes(f),
        _levels(f),
    ]


def _full_sections(
    as_of: int, symbols: Sequence[SymbolFacts], account: AccountFacts | None
) -> list[Section]:
    out = [_header(as_of, symbols[0].wake, [f.symbol for f in symbols])]
    for f in symbols:
        out += _symbol_sections(f)
    out.append(_account(account, symbols))
    out += [_orders(f) for f in symbols]
    return out


def _render(sections: Sequence[Section], cut: Sequence[str]) -> str:
    lines = [line for s in sections if s.kind not in cut for line in s.lines]
    if cut:
        names = [CUT_LABELS[kind] for kind in CUT_ORDER if kind in cut]
        lines.append("cut: " + ", ".join(names))
    return "\n".join(lines)


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)] + "..."


def _data_of(sections: Sequence[Section], cut: Sequence[str]) -> dict[str, object]:
    out: dict[str, object] = {}
    for s in sections:
        if s.kind not in cut and s.data:
            out[s.kind] = s.data
    return out


def _fit(sections: list[Section], limit: int) -> tuple[str, tuple[str, ...]]:
    cut: list[str] = []
    text = _render(sections, cut)
    for kind in CUT_ORDER:
        if len(text) <= limit:
            break
        if any(s.kind == kind for s in sections):
            cut.append(kind)
            text = _render(sections, cut)
    return _truncate(text, limit), tuple(CUT_LABELS[k] for k in CUT_ORDER if k in cut)


def build_briefing(
    as_of: int,
    symbols: Sequence[SymbolFacts],
    account: AccountFacts | None,
    max_tokens: int,
) -> Briefing:
    """The full briefing for 1 to 3 symbols, cut to the token budget in the fixed order."""
    return build_briefing_chars(as_of, symbols, account, budget_chars(max_tokens))


def build_briefing_chars(
    as_of: int,
    symbols: Sequence[SymbolFacts],
    account: AccountFacts | None,
    limit: int,
) -> Briefing:
    """As build_briefing, cut to a number of characters (a session keeps part of its budget)."""
    sections = _full_sections(as_of, symbols, account)
    text, cut = _fit(sections, limit)
    kept = [s.kind for s in sections if s.kind not in cut]
    data = _data_of(sections, cut_kinds(cut))
    return Briefing(text, cut, {"as_of_ms": as_of, "sections": kept, "values": data})


def cut_kinds(labels: Sequence[str]) -> list[str]:
    reverse = {label: kind for kind, label in CUT_LABELS.items()}
    return [reverse[label] for label in labels]


def _fit_rows(head: Sequence[str], rows: Sequence[str], title: str, limit: int) -> tuple[str, int]:
    """As many rows as fit, with a note on how many were left out; returns the count left out."""
    kept = list(rows)
    while True:
        lines = [*head, title, *kept]
        left = len(rows) - len(kept)
        if left:
            lines.append(f"cut: {left} rows")
        text = "\n".join(lines)
        if len(text) <= limit or not kept:
            return _truncate(text, limit), left
        kept.pop()


def build_detail(
    as_of: int,
    symbols: Sequence[SymbolFacts],
    detail: str,
    max_tokens: int,
) -> Briefing:
    """One section in full (within the budget): candles, book, trades or orders."""
    return build_detail_chars(as_of, symbols, detail, budget_chars(max_tokens))


def build_detail_chars(
    as_of: int,
    symbols: Sequence[SymbolFacts],
    detail: str,
    limit: int,
) -> Briefing:
    """As build_detail, cut to a number of characters."""
    if detail not in DETAILS:
        raise ValueError(f"unknown detail {detail}")
    head = [_header(as_of, symbols[0].wake, [f.symbol for f in symbols]).lines[0]]
    head += [line for f in symbols for line in _market(f).lines]
    rows, title = _detail_rows(detail, symbols[0], symbols)
    text, left = _fit_rows(head, rows, title, limit)
    cut: tuple[str, ...] = ("rows",) if left else ()
    return Briefing(text, cut, {"as_of_ms": as_of, "detail": detail, "rows": len(rows) - left})


def _detail_rows(
    detail: str, f: SymbolFacts, symbols: Sequence[SymbolFacts]
) -> tuple[list[str], str]:
    if detail == "candles":
        candles = list(f.candles.get(f.wake, ()))[-DETAIL_CANDLES:]
        rows = [
            f"{utc_minute(c.t)[11:16]} o {fmt_price(_dec(c.o), f.tick)} "
            f"h {fmt_price(_dec(c.h), f.tick)} l {fmt_price(_dec(c.l), f.tick)} "
            f"c {fmt_price(_dec(c.c), f.tick)} v {_amount(_dec(c.v))}"
            for c in candles
        ]
        return rows, f"Candles {f.symbol} {f.wake} (last {len(rows)}, oldest first)"
    if detail == "book":
        rows: list[str] = []
        for item in symbols:
            book = item.book
            if book is None:
                rows.append(f"{item.symbol} book not available yet")
                continue
            for p, q in book.bids[:DETAIL_BOOK_LEVELS]:
                rows.append(f"bid {fmt_price(p, item.tick)} x {fmt_qty(q, item.step)}")
            for p, q in book.asks[:DETAIL_BOOK_LEVELS]:
                rows.append(f"ask {fmt_price(p, item.tick)} x {fmt_qty(q, item.step)}")
        return rows, f"Book {f.symbol} (10 levels a side)"
    if detail == "trades":
        recent = list(f.trades)[-DETAIL_TRADES:]
        rows = [
            f"{utc_minute(t.time)[11:19]} {t.taker_side.value} {fmt_qty(t.qty, f.step)} "
            f"@ {fmt_price(t.price, f.tick)}"
            for t in recent
        ]
        return rows, f"Trades {f.symbol} (last {len(rows)} from the stream)"
    rows = [_order_text(o, f) for o in f.orders]
    return rows, f"Open orders {f.symbol}"
