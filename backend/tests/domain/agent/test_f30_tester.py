"""F30 tester (non-network): indicators against NumPy and pandas references on the recorded 1h
fixture (AC1), the book ratio and the wall rule with known books, the token budget and the cut
notes for 1 to 3 symbols, determinism, the timing with three fake symbols, and a stream-less symbol.

Nothing here touches the network; the fixture was downloaded once by the network test file."""

import json
import math
import time
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest
from application.briefing_support import NOW, FakeMarket, candles_for, store
from application.paper_support import BTCUSDT, Clock, QueueStream

from domain.agent.facts import symbol
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.trading_store import SqliteTradingStore
from papertrading.application.briefing import BriefingService
from papertrading.application.paper_book import PaperBook
from papertrading.application.tickers import TIMEFRAME_MS, TickerService
from papertrading.application.trading import Trading
from papertrading.application.wallets import WalletService
from papertrading.domain.agent import indicators
from papertrading.domain.agent.briefing import (
    AccountFacts,
    BalanceFact,
    OrderFact,
    PositionFact,
    build_briefing,
)
from papertrading.domain.exchange.book import OrderBook, PublicTrade
from papertrading.domain.models import Candle, Side

D = Decimal
FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "btcusdt_1h_1000.json"
REL = 1e-9
HOUR = TIMEFRAME_MS["1h"]
DAY = TIMEFRAME_MS["1d"]
CUT_PREFIX = {
    "open orders": "Orders   ",
    "levels": "Levels   ",
    "last closes": "Last ",
    "volume": "Volume   ",
    "momentum": "Momentum ",
    "book": "Book     ",
}
SPEC_CUT_ORDER = ("open orders", "levels", "last closes", "volume", "momentum")


def _load_fixture() -> list[Candle]:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    rows = data["candles"]
    assert len(rows) == 1000
    return [
        Candle(r["t"], float(r["o"]), float(r["h"]), float(r["l"]), float(r["c"]), float(r["v"]))
        for r in rows
    ]


CANDLES = _load_fixture()
CLOSES = [c.c for c in CANDLES]
VOLUMES = [c.v for c in CANDLES]
FRAME = pd.DataFrame({"h": [c.h for c in CANDLES], "l": [c.l for c in CANDLES], "c": CLOSES})


def _close(actual: float | None, expected: float) -> None:
    assert actual is not None
    assert math.isclose(actual, expected, rel_tol=REL, abs_tol=0.0), (actual, expected)


# --- AC1: indicators against NumPy / pandas references on 1,000 real candles -------------------


@pytest.mark.parametrize("period", [20, 50, 200])
def test_ema_matches_pandas_ewm(period: int) -> None:
    ref = pd.Series(CLOSES).ewm(span=period, adjust=False).mean().iloc[-1]
    _close(indicators.ema(CLOSES, period), float(ref))


def test_rsi14_wilder_matches_pandas_reference() -> None:
    delta = pd.Series(CLOSES).diff().iloc[1:]
    gain = delta.clip(lower=0.0).reset_index(drop=True)
    loss = (-delta.clip(upper=0.0)).reset_index(drop=True)
    # Wilder: seeded with the simple mean of the first 14 changes, then alpha = 1/14.
    avg_gain = pd.Series([gain.iloc[:14].mean(), *gain.iloc[14:].tolist()])
    avg_loss = pd.Series([loss.iloc[:14].mean(), *loss.iloc[14:].tolist()])
    g = avg_gain.ewm(alpha=1 / 14, adjust=False).mean().iloc[-1]
    s = avg_loss.ewm(alpha=1 / 14, adjust=False).mean().iloc[-1]
    _close(indicators.rsi(CLOSES, 14), float(100.0 - 100.0 / (1.0 + g / s)))


def test_macd_12_26_9_matches_pandas_reference() -> None:
    closes = pd.Series(CLOSES)
    fast = closes.ewm(span=12, adjust=False).mean()
    slow = closes.ewm(span=26, adjust=False).mean()
    line = (fast - slow).iloc[25:].reset_index(drop=True)
    signal = line.ewm(span=9, adjust=False).mean()
    got = indicators.macd(CLOSES)
    assert got is not None
    _close(got.line, float(line.iloc[-1]))
    _close(got.signal, float(signal.iloc[-1]))
    _close(got.histogram, float(line.iloc[-1] - signal.iloc[-1]))


def test_atr14_wilder_matches_pandas_reference() -> None:
    prev_close = FRAME["c"].shift(1)
    tr = pd.concat(
        [
            FRAME["h"] - FRAME["l"],
            (FRAME["h"] - prev_close).abs(),
            (FRAME["l"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    tr = tr.iloc[1:].reset_index(drop=True)
    seeded = pd.Series([tr.iloc[:14].mean(), *tr.iloc[14:].tolist()])
    ref = seeded.ewm(alpha=1 / 14, adjust=False).mean().iloc[-1]
    _close(indicators.atr(CANDLES, 14), float(ref))


def test_bollinger_width_pct_matches_pandas_reference() -> None:
    window = pd.Series(CLOSES).iloc[-20:]
    ref = 2 * 2.0 * window.std(ddof=0) / window.mean() * 100.0
    _close(indicators.bollinger_width_pct(CLOSES, 20, 2.0), float(ref))


def test_volume_ratio_matches_pandas_reference() -> None:
    _close(indicators.volume_ratio(VOLUMES, 20), VOLUMES[-1] / pd.Series(VOLUMES).tail(20).mean())


def test_levels_match_pandas_on_daily_candles() -> None:
    daily = [
        Candle(i * DAY, 100.0, 100.0 + (i * 7) % 23, 80.0 - (i * 5) % 17, 90.0, 1.0)
        for i in range(30)
    ]
    frame = pd.DataFrame({"h": [c.h for c in daily], "l": [c.l for c in daily]})
    got = indicators.levels(daily)
    assert got is not None
    assert got.prior_day_high == frame["h"].iloc[-1]
    assert got.prior_day_low == frame["l"].iloc[-1]
    assert got.week_high == frame["h"].iloc[-7:].max()
    assert got.week_low == frame["l"].iloc[-7:].min()


def test_short_histories_give_none_not_a_value() -> None:
    closes = CLOSES[:150]
    assert indicators.ema(closes, 200) is None
    assert indicators.ema(closes, 50) is not None
    assert indicators.rsi(CLOSES[:14], 14) is None
    assert indicators.macd(CLOSES[:30]) is None
    assert indicators.atr(CANDLES[:14], 14) is None
    assert indicators.volume_ratio(VOLUMES[:19], 20) is None


def test_short_histories_render_as_na_in_the_text() -> None:
    base = symbol()
    short = {tf: tuple(candles_for(tf, 5)) for tf in base.candles}
    text = build_briefing(NOW, [replace(base, candles=short)], None, 2500).text
    assert "Trend    15m n/a  1h n/a  4h n/a  1d n/a" in text
    assert "RSI14 15m n/a, 1h n/a" in text
    assert "MACD 1h n/a" in text


# --- hand checks on three points -----------------------------------------------------------------


def test_trend_by_hand_on_three_points() -> None:
    assert indicators.trend(10.0, 9.0, 11.0) == "up"  # EMA20 > EMA50 and close above EMA20
    assert indicators.trend(9.0, 10.0, 8.0) == "down"  # mirror
    assert indicators.trend(10.0, 9.0, 9.5) == "flat"  # EMA20 > EMA50 but close below EMA20
    assert indicators.trend(None, 9.0, 9.5) is None


def test_levels_by_hand_on_three_points() -> None:
    # 10 daily candles; the 7-day window is indices 3..9. Index 2 is a spike outside the window.
    daily = [Candle(i * DAY, 100.0, 100.0 + i, 90.0 + i, 95.0, 1.0) for i in range(10)]
    daily[2] = Candle(2 * DAY, 100.0, 500.0, 1.0, 95.0, 1.0)
    daily[5] = Candle(5 * DAY, 100.0, 150.0, 60.0, 95.0, 1.0)
    got = indicators.levels(daily)
    assert got is not None
    assert (got.prior_day_high, got.prior_day_low) == (109.0, 99.0)
    assert (got.week_high, got.week_low) == (150.0, 60.0)
    assert indicators.levels([]) is None


# --- book ratio and walls (known books) ----------------------------------------------------------


def _levels(prices: list[str], qtys: list[str]) -> tuple[tuple[D, D], ...]:
    return tuple((D(p), D(q)) for p, q in zip(prices, qtys, strict=True))


def _book_text(bids: tuple[tuple[D, D], ...], asks: tuple[tuple[D, D], ...]) -> str:
    base = symbol()
    text = build_briefing(
        NOW, [replace(base, book=OrderBook("BTCUSDT", NOW, bids, asks))], None, 6000
    ).text
    return next(line for line in text.splitlines() if line.startswith("Book"))


def test_book_ratio_is_top_ten_bid_qty_over_top_ten_ask_qty() -> None:
    bid_prices = [f"{100 - 0.01 * i:.2f}" for i in range(20)]
    ask_prices = [f"{100.02 + 0.01 * i:.2f}" for i in range(20)]
    # Top 10 bids sum to 30.0, top 10 asks to 20.0; levels 11 to 20 are huge and must not count.
    bids = _levels(bid_prices, ["3.0"] * 10 + ["100.0"] * 10)
    asks = _levels(ask_prices, ["2.0"] * 10 + ["100.0"] * 10)
    assert "bids/asks top 10: 1.50 (more bids)" in _book_text(bids, asks)


def test_book_ratio_with_decimals_and_more_asks() -> None:
    bids = _levels(["100.00"] * 10 + ["99.00"] * 10, ["0.71"] * 10 + ["9.0"] * 10)  # sum 7.10
    asks = _levels(["100.02"] * 10 + ["101.00"] * 10, ["0.53"] * 10 + ["9.0"] * 10)  # sum 5.30
    text = _book_text(bids, asks)
    assert "bids/asks top 10: 1.34 (more bids)" in text  # 7.10 / 5.30 = 1.3396
    flipped = _book_text(asks, bids)
    assert "bids/asks top 10: 0.75 (more asks)" in flipped  # 5.30 / 7.10 = 0.7465


def _wall_book(ask_qty_at_3: str, extra_far_ask: str | None = None) -> str:
    bids = _levels([f"{100 - 0.01 * i:.2f}" for i in range(20)], ["1.0"] * 20)
    asks = [f"{100.02 + 0.01 * i:.2f}" for i in range(20)]
    qtys = ["1.0"] * 20
    qtys[3] = ask_qty_at_3  # ask 100.05, inside +-1% of mid 100.01
    if extra_far_ask is not None:
        asks[19] = "102.00"  # outside +-1% of mid
        qtys[19] = extra_far_ask
    return _book_text(bids, _levels(asks, qtys))


def test_wall_not_shown_at_2_9_times_the_median() -> None:
    assert "walls: none" in _wall_book("2.9")


def test_wall_shown_at_3_1_times_the_median() -> None:
    assert "walls: ask 100.05 x 3.10000 BTC" in _wall_book("3.1")  # qty on step 0.00001


def test_biggest_level_outside_one_percent_is_no_wall() -> None:
    assert "walls: none" in _wall_book("1.0", extra_far_ask="50.0")


# --- budget and cut notes (1, 2 and 3 symbols, many open orders) --------------------------------


def _orders(count: int, prefix: str) -> tuple[OrderFact, ...]:
    return tuple(
        OrderFact(
            order_id=i,
            side=Side.BUY if i % 2 else Side.SELL,
            type="LIMIT",
            quantity=D("0.01000"),
            price=D("61000.00") + D(i),
            stop=None,
        )
        for i in range(count)
    )


def _symbols(count: int) -> list:
    names = ["BTCUSDT", "ETHUSDT", "SOLUSDT"][:count]
    out = []
    for name in names:
        base = name[:-4]
        out.append(
            replace(
                symbol(
                    orders=_orders(40, name),
                    position=PositionFact(base, D("0.5"), D("60000.00"), D("921.00")),
                ),
                symbol=name,
                base=base,
            )
        )
    return out


ACCOUNT = AccountFacts(
    balances=(
        BalanceFact("USDT", D("9990"), D("10"), D("9990")),
        BalanceFact("BTC", D("0.5"), D("0"), D("30921")),
        BalanceFact("ETH", D("1.25"), D("0"), D("3000")),
    ),
    equity=D("44911"),
)


@pytest.mark.parametrize("count", [1, 2, 3])
def test_budget_every_max_tokens_from_300_to_6000(count: int) -> None:
    facts = _symbols(count)
    for tokens in range(300, 6001, 50):
        built = build_briefing(NOW, facts, ACCOUNT, tokens)
        text = built.text
        lines = text.splitlines()
        limit = tokens * 3.6
        assert len(text) <= limit, (tokens, len(text), limit)
        assert lines[0].startswith("BRIEFING"), tokens
        # Market, trend and account are never cut.
        assert sum(line.startswith("Trend") for line in lines) == count, tokens
        assert sum("  last " in line and "24h" in line for line in lines) == count, tokens
        assert any(line.startswith("Account") for line in lines), tokens
        assert not {"market", "trend", "account"} & set(built.cut), tokens
        # The cut note, when present, is the last line and lists exactly what was removed.
        if built.cut:
            assert lines[-1] == "cut: " + ", ".join(built.cut), (tokens, lines[-1])
        else:
            assert not any(line.startswith("cut:") for line in lines), tokens
        for kind, prefix in CUT_PREFIX.items():
            present = sum(line.startswith(prefix) for line in lines)
            assert present == (0 if kind in built.cut else count), (tokens, kind, present)
        # Cuts follow the spec order: a later section is never cut while an earlier one is kept.
        cut_spec = [k for k in SPEC_CUT_ORDER if k in built.cut]
        assert cut_spec == [k for k in SPEC_CUT_ORDER if k in built.cut]
        if cut_spec:
            assert cut_spec == list(SPEC_CUT_ORDER[: len(cut_spec)]), (tokens, built.cut)


def test_budget_at_300_tokens_keeps_header_and_market_line() -> None:
    built = build_briefing(NOW, _symbols(3), ACCOUNT, 300)
    lines = built.text.splitlines()
    assert lines[0].startswith("BRIEFING")
    assert lines[1].startswith("BTCUSDT  last")
    assert len(built.text) <= 300 * 3.6


# --- determinism (service level, fake sources) ----------------------------------------------------


def _info(name: str):  # type: ignore[no-untyped-def]
    return replace(BTCUSDT, symbol=name, base_asset=name[:-4])


async def _rig(tmp_path: Path, names: tuple[str, ...], data, clock_now: int = NOW):  # type: ignore[no-untyped-def]
    clock = Clock(clock_now)
    infos = {n: _info(n) for n in names}

    async def catalog():  # type: ignore[no-untyped-def]
        return infos, {}

    feed = QueueStream()
    book = PaperBook(
        SqliteTradingStore(Database(tmp_path / "paper.sqlite")),
        lambda: feed,
        catalog,
        clock,
        {"USDT": D("10000")},
    )
    await book.ensure_started()
    market = FakeMarket(data)
    trading = Trading(book, TickerService(market, clock.__call__, market))
    return clock, book, trading, WalletService(book), market


def _ob(name: str, t: int) -> OrderBook:
    bids = tuple((D("61842.00") - D("0.01") * i, D("1.0")) for i in range(20))
    asks = tuple((D("61842.50") + D("0.01") * i, D("1.0")) for i in range(20))
    return OrderBook(name, t, bids, asks)


async def test_same_inputs_different_wall_clocks_give_identical_text(tmp_path: Path) -> None:
    names = ("BTCUSDT", "ETHUSDT")
    _clock, book, trading, wallets, _ = await _rig(tmp_path, names, store())
    for name in names:
        await book.live.handle(_ob(name, NOW))
    first_service = BriefingService(trading, wallets, lambda: NOW)
    await first_service.briefing(list(names), "15m", True)  # warm: starts the trade log
    for trade_time, qty, side in ((NOW - 30_000, "1", Side.BUY), (NOW - 10_000, "3", Side.SELL)):
        await book.live.handle(
            PublicTrade("BTCUSDT", trade_time, D("61842.10"), D(qty), side, str(trade_time))
        )
    early = await first_service.briefing(list(names), "15m", True)
    late_service = BriefingService(trading, wallets, lambda: NOW + 90_000)  # same 15m candle
    late = await late_service.briefing(list(names), "15m", True)
    assert early.briefing.text.encode() == late.briefing.text.encode()
    assert "taker buys" in early.briefing.text
    await first_service.close()
    await book.close()


async def test_a_change_only_in_the_forming_candle_gives_identical_text(tmp_path: Path) -> None:
    clock, book, trading, wallets, market = await _rig(tmp_path, ("BTCUSDT",), store())
    await book.live.handle(_ob("BTCUSDT", NOW))
    service = BriefingService(trading, wallets, clock.__call__)
    before = (await service.briefing(["BTCUSDT"], "15m", False)).briefing.text
    end = NOW - NOW % TIMEFRAME_MS["15m"]
    market.store["15m"] = market.store["15m"] + [Candle(end, 1.0, 9e9, 0.1, 5e8, 1e9)]
    forming_a = (await service.briefing(["BTCUSDT"], "15m", False)).briefing.text
    market.store["15m"] = [*market.store["15m"][:-1], Candle(end, 2.0, 1.0, 1.5, 1.7, 3.0)]
    forming_b = (await service.briefing(["BTCUSDT"], "15m", False)).briefing.text
    assert before == forming_a == forming_b
    await service.close()
    await book.close()


# --- timing and stream-less symbols (fake sources) -----------------------------------------------


async def test_three_symbols_warm_under_three_seconds_with_fakes(tmp_path: Path) -> None:
    names = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
    clock, book, trading, wallets, _ = await _rig(tmp_path, names, store())
    for name in names:
        await book.live.handle(_ob(name, NOW))
    service = BriefingService(trading, wallets, clock.__call__)
    await service.briefing(list(names), "15m", True)  # cold: fills the candle cache
    started = time.perf_counter()
    result = await service.briefing(list(names), "15m", True)
    elapsed = time.perf_counter() - started
    print(f"\n3 fake symbols warm: {elapsed:.3f} s")
    assert result.symbols == names
    assert elapsed < 3.0
    await service.close()
    await book.close()


async def test_stream_less_symbol_says_not_available_yet_and_returns_under_four_seconds(
    tmp_path: Path,
) -> None:
    clock, book, trading, wallets, _ = await _rig(tmp_path, ("ETHUSDT",), store())
    service = BriefingService(trading, wallets, clock.__call__)
    started = time.perf_counter()
    result = await service.briefing(["ETHUSDT"], "15m", False)
    elapsed = time.perf_counter() - started
    print(f"\nstream-less symbol: {elapsed:.2f} s")
    assert "not available yet" in result.briefing.text
    assert "Book     not available yet" in result.briefing.text
    assert elapsed < 4.0
    await service.close()
    await book.close()
