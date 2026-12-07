"""F30 briefing text: layout, number formatting, the token budget and its cuts, detail sections,
and determinism. Inputs are built from seeded candles (facts.py)."""

from dataclasses import replace
from decimal import Decimal

from domain.agent.facts import NOW, account, held, order, symbol
from papertrading.domain.agent.briefing import (
    CUT_LABELS,
    CUT_ORDER,
    build_briefing,
    build_detail,
    fmt_price,
    fmt_qty,
)
from papertrading.domain.exchange.book import OrderBook

D = Decimal
ORDERED = [
    "BRIEFING",
    "BTCUSDT",
    "Trend",
    "Momentum",
    "Volume",
    "Book",
    "Last 12",
    "Levels",
    "Account",
    "Position",
    "Orders",
]


def _busy() -> list[object]:
    """Three symbols with open orders: long enough to need cuts at small budgets."""
    orders = tuple(order(i) for i in range(1, 6))
    return [
        symbol(orders=orders, position=held(), big="500"),
        symbol(orders=orders),
        symbol(orders=orders),
    ]


def test_full_briefing_has_every_section_in_the_stated_order() -> None:
    built = build_briefing(NOW, [symbol(orders=(order(),), position=held())], account(), 2500)
    lines = built.text.splitlines()
    starts = [next(i for i, line in enumerate(lines) if key in line) for key in ORDERED]
    assert starts == sorted(starts)
    assert built.cut == ()
    assert "cut:" not in built.text
    assert lines[0].startswith("BRIEFING 2023-11-19 02:13 UTC")


def test_numbers_carry_their_units_and_precision() -> None:
    text = build_briefing(NOW, [symbol(orders=(order(),), position=held())], account(), 2500).text
    assert "last 61,842.10" in text
    assert "range 60,110.00-62,300.00" in text
    assert "RSI14 15m " in text and "1h " in text
    assert "ATR14 1h" in text and "%)" in text
    assert "USDT" in text


def test_every_budget_is_respected_and_the_header_and_market_always_remain() -> None:
    facts = _busy()
    for tokens in (300, 400, 600, 900, 1500, 2500, 6000):
        built = build_briefing(NOW, facts, account(), tokens)  # type: ignore[arg-type]
        assert len(built.text) <= tokens * 3.6
        lines = built.text.splitlines()
        assert lines[0].startswith("BRIEFING")
        assert any(line.startswith("BTCUSDT  last") for line in lines)
        assert any(line.startswith("Trend") for line in lines)
        assert any(line.startswith("Account") for line in lines)


def test_at_300_tokens_the_header_and_market_line_are_valid_and_cuts_are_noted() -> None:
    built = build_briefing(NOW, _busy(), account(), 300)  # type: ignore[arg-type]
    assert built.text.splitlines()[0].startswith("BRIEFING")
    assert "BTCUSDT  last 61,842.10" in built.text
    assert built.text.splitlines()[-1].startswith("cut: ")
    assert "open orders" in built.cut
    assert "levels" in built.cut and "last closes" in built.cut


def test_cuts_follow_the_stated_order() -> None:
    cuts_seen: list[tuple[str, ...]] = []
    for tokens in range(300, 3000, 50):
        cuts_seen.append(build_briefing(NOW, _busy(), account(), tokens).cut)  # type: ignore[arg-type]
    labels = [CUT_LABELS[k] for k in CUT_ORDER]
    for cut in cuts_seen:
        assert list(cut) == labels[: len(cut)]
    assert max(len(c) for c in cuts_seen) >= 4


def test_the_same_inputs_give_the_same_text() -> None:
    first = build_briefing(NOW, _busy(), account(), 2500)  # type: ignore[arg-type]
    second = build_briefing(NOW, _busy(), account(), 2500)  # type: ignore[arg-type]
    assert first.text.encode() == second.text.encode()
    assert first.data == second.data


def test_a_missing_book_says_not_available_yet() -> None:
    built = build_briefing(NOW, [symbol(with_book=False)], account(), 2500)
    assert "Book     not available yet" in built.text


def test_walls_appear_only_when_three_times_the_median_size() -> None:
    with_wall = build_briefing(NOW, [symbol(big="500")], account(), 2500).text
    assert "walls: ask 61,842.30 x 500.00000 BTC" in with_wall
    no_wall = build_briefing(NOW, [symbol()], account(), 2500).text
    assert "walls: none" in no_wall


def test_fmt_price_and_qty_round_to_tick_and_step() -> None:
    assert fmt_price(D("61842.105"), D("0.01")) == "61,842.11"
    assert fmt_price(D("61842.4"), D("1")) == "61,842"
    assert fmt_qty(D("0.123456789"), D("0.00001")) == "0.12346"


def test_detail_candles_is_capped_at_48_rows_and_fits_the_budget() -> None:
    built = build_detail(NOW, [symbol()], "candles", 2500)
    rows = [line for line in built.text.splitlines() if " o " in line]
    assert 0 < len(rows) <= 48
    assert len(built.text) <= 2500 * 3.6


def test_detail_book_has_ten_levels_a_side() -> None:
    built = build_detail(NOW, [symbol()], "book", 2500)
    lines = built.text.splitlines()
    assert sum(1 for line in lines if line.startswith("bid ")) == 10
    assert sum(1 for line in lines if line.startswith("ask ")) == 10


def test_detail_trades_and_orders_are_shown_in_full() -> None:
    trades = build_detail(NOW, [symbol()], "trades", 2500).text
    assert trades.count("@ 61,842.10") == 6
    orders = build_detail(NOW, [symbol(orders=(order(1), order(2)))], "orders", 2500).text
    assert "#1 SELL STOP_LOSS" in orders and "#2 SELL STOP_LOSS" in orders


def test_detail_is_cut_to_the_budget_with_a_note() -> None:
    built = build_detail(NOW, [symbol()], "candles", 300)
    assert len(built.text) <= 300 * 3.6
    assert built.cut == ("rows",)
    assert "cut:" in built.text


def test_the_structured_values_are_the_shown_values() -> None:
    built = build_briefing(NOW, [symbol()], account(), 2500)
    values = built.data["values"]
    assert isinstance(values, dict)
    market = values["market"]
    assert isinstance(market, dict)
    assert market["last"] == "61,842.10"
    assert "BTCUSDT  last 61,842.10" in built.text


def test_a_book_with_no_levels_gives_a_spread_n_a_line() -> None:
    facts = symbol()
    thin = replace(facts, book=OrderBook("BTCUSDT", NOW, (), ()))
    built = build_briefing(NOW, [thin], account(), 2500)
    assert "spread n/a" in built.text


def test_a_thin_book_shows_no_ratio_and_no_walls() -> None:
    facts = symbol(big="500")
    full = facts.book
    assert full is not None
    few = replace(facts, book=OrderBook("BTCUSDT", NOW, full.bids[:3], full.asks))
    line = next(
        s
        for s in build_briefing(NOW, [few], account(), 2500).text.splitlines()
        if s.startswith("Book")
    )
    assert line == ("Book     spread 0.10 (0.00%) | book: thin (3 bids, 20 asks), ratio not shown")


def test_a_one_sided_book_is_thin() -> None:
    facts = symbol()
    book = facts.book
    assert book is not None
    skewed = tuple((p, q * D("0.001")) for p, q in book.asks)
    thin = replace(facts, book=OrderBook("BTCUSDT", NOW, book.bids, skewed))
    text = build_briefing(NOW, [thin], account(), 2500).text
    assert "book: thin (20 bids, 20 asks), ratio not shown" in text
    assert "walls" not in text


def test_a_full_book_still_shows_the_ratio() -> None:
    text = build_briefing(NOW, [symbol()], account(), 2500).text
    assert "bids/asks top 10:" in text and "book: thin" not in text


def test_ema200_position_is_shown_for_the_wake_timeframe_and_1h() -> None:
    text = build_briefing(NOW, [symbol()], account(), 2500).text
    trend = next(line for line in text.splitlines() if line.startswith("Trend"))
    assert "vs EMA200: 15m above (+" in trend and ", 1h above (+" in trend


def test_ema200_is_n_a_with_a_short_history() -> None:
    facts = symbol()
    short = dict(facts.candles)
    short["15m"] = tuple(facts.candles["15m"][-150:])
    shorter = replace(facts, candles=short)
    trend = build_briefing(NOW, [shorter], account(), 2500).text.splitlines()[2]
    assert "vs EMA200: 15m n/a" in trend
