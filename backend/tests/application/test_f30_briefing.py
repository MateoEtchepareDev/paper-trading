"""F30 briefing service with fake sources: validation codes, closed candles only, the stream
trades window, the account lines (equal to the wallet, orders and positions), missing books, caching
and speed. Nothing here touches the network."""

import time
from decimal import Decimal
from pathlib import Path

import pytest

from application.briefing_support import NOW, FakeMarket, store
from application.paper_support import Clock, book_event, make_book, trade
from papertrading.application.briefing import BriefingService
from papertrading.application.paper_book import PaperBook
from papertrading.application.tickers import TIMEFRAME_MS, TickerService
from papertrading.application.trading import PlaceArgs, Trading
from papertrading.application.wallets import WalletService
from papertrading.domain.errors import DomainError
from papertrading.domain.exchange.wallet import WalletKind
from papertrading.domain.models import Candle, OrderType, Side

D = Decimal
ASK_BID = {"asks": [("61842.50", "2")], "bids": [("61842.00", "3")]}


async def _rig(
    tmp_path: Path, data: dict[str, list[Candle]], book_wait_s: float = 0.05
) -> tuple[BriefingService, PaperBook, Trading, WalletService, FakeMarket]:
    clock = Clock(NOW)
    book, _, _ = make_book(tmp_path / "paper.sqlite", clock)
    await book.ensure_started()
    market = FakeMarket(data)
    trading = Trading(book, TickerService(market, clock.__call__, market))
    wallets = WalletService(book)
    service = BriefingService(trading, wallets, clock.__call__, book_wait_s)
    return service, book, trading, wallets, market


async def test_briefing_for_btcusdt_has_the_sections_and_the_book(tmp_path: Path) -> None:
    service, book, _, _, _ = await _rig(tmp_path, store())
    await book.live.handle(book_event(NOW, **ASK_BID))
    result = await service.briefing(["btcusdt"], "15m", True)
    lines = result.briefing.text.splitlines()
    assert lines[0].startswith("BRIEFING")
    for prefix in ("BTCUSDT  last", "Trend", "Momentum", "Volume", "Book", "Levels", "Account"):
        assert any(line.startswith(prefix) for line in lines), prefix
    assert "not available yet" not in result.briefing.text
    assert result.symbols == ("BTCUSDT",)
    await service.close()
    await book.close()


async def test_candles_come_from_the_wake_timeframe_and_1h_4h_1d(tmp_path: Path) -> None:
    service, book, _, _, market = await _rig(tmp_path, store())
    await service.briefing(["BTCUSDT"], "15m", False)
    assert set(market.candle_calls) == {"15m", "1h", "4h", "1d"}
    await service.close()
    await book.close()


async def test_a_forming_candle_never_changes_the_text(tmp_path: Path) -> None:
    service, book, _, _, market = await _rig(tmp_path, store())
    await book.live.handle(book_event(NOW, **ASK_BID))
    before = (await service.briefing(["BTCUSDT"], "15m", False)).briefing.text
    end = NOW - NOW % TIMEFRAME_MS["15m"]
    market.store["15m"] = market.store["15m"] + [Candle(end, 1.0, 9e9, 0.1, 5e8, 1e9)]
    after = (await service.briefing(["BTCUSDT"], "15m", False)).briefing.text
    assert before == after
    await service.close()
    await book.close()


async def test_the_same_inputs_give_byte_identical_text(tmp_path: Path) -> None:
    service, book, _, _, _ = await _rig(tmp_path, store())
    await book.live.handle(book_event(NOW, **ASK_BID))
    first = await service.briefing(["BTCUSDT"], "15m", True)
    second = await service.briefing(["BTCUSDT"], "15m", True)
    assert first.briefing.text.encode() == second.briefing.text.encode()
    await service.close()
    await book.close()


async def test_a_missing_book_says_not_available_yet_and_is_not_an_error(tmp_path: Path) -> None:
    service, book, _, _, _ = await _rig(tmp_path, store(), book_wait_s=0.05)
    result = await service.briefing(["BTCUSDT"], "15m", False)
    assert "Book     not available yet" in result.briefing.text
    await service.close()
    await book.close()


async def test_stream_trades_older_than_five_minutes_are_left_out(tmp_path: Path) -> None:
    service, book, _, _, _ = await _rig(tmp_path, store())
    await book.live.handle(book_event(NOW, **ASK_BID))
    # The trade log starts with the first briefing, so the stream is watched before trades arrive.
    await service.briefing(["BTCUSDT"], "15m", False)
    await book.live.handle(trade(NOW - 600_000, "61842.00", "9", Side.BUY, "old"))
    await book.live.handle(trade(NOW - 60_000, "61842.00", "1", Side.BUY, "new1"))
    await book.live.handle(trade(NOW - 30_000, "61842.00", "1", Side.SELL, "new2"))
    text = (await service.briefing(["BTCUSDT"], "15m", False)).briefing.text
    assert "taker buys 50% of last 5 min" in text
    await service.close()
    await book.close()


async def test_account_lines_equal_wallet_orders_and_positions(tmp_path: Path) -> None:
    service, book, trading, wallets, _ = await _rig(tmp_path, store())
    await book.live.handle(book_event(NOW, **ASK_BID))
    await trading.place(PlaceArgs("BTCUSDT", Side.BUY, OrderType.LIMIT, D("0.01"), price=D("1000")))
    usdt = next(b for b in await wallets.balances(WalletKind.SPOT) if b.asset == "USDT")
    open_orders = await trading.orders("open", "BTCUSDT", 50, 0)
    text = (await service.briefing(["BTCUSDT"], "15m", True)).briefing.text
    assert usdt.free == D("9990")
    assert "USDT 9,990 free" in text
    assert len(open_orders) == 1
    assert "Orders   BTCUSDT 1 open: #1 BUY LIMIT 0.01000 @ 1,000.00" in text
    await service.close()
    await book.close()


async def test_unknown_symbols_and_bad_arguments_give_codes_with_hints(tmp_path: Path) -> None:
    service, book, _, _, _ = await _rig(tmp_path, store())
    cases: list[tuple[list[str], str, str | None, int, str]] = [
        (["NOPEUSDT"], "15m", None, 2500, "unknown_symbol"),
        (["BTCUSDT", "ETHUSDT", "BNBUSDT", "XRPUSDT"], "15m", None, 2500, "invalid_request"),
        ([], "15m", None, 2500, "invalid_request"),
        (["BTCUSDT"], "3m", None, 2500, "invalid_request"),
        (["BTCUSDT"], "15m", "everything", 2500, "invalid_request"),
        (["BTCUSDT"], "15m", None, 100, "invalid_request"),
    ]
    for symbols, frame, detail, tokens, code in cases:
        with pytest.raises(DomainError) as raised:
            await service.briefing(symbols, frame, False, detail, tokens)
        assert raised.value.info.code == code
        assert raised.value.info.hint
    await service.close()
    await book.close()


async def test_a_warm_briefing_makes_no_candle_calls_and_is_fast(tmp_path: Path) -> None:
    service, book, _, _, market = await _rig(tmp_path, store())
    await book.live.handle(book_event(NOW, **ASK_BID))
    await service.briefing(["BTCUSDT"], "15m", True)
    calls = len(market.candle_calls)
    started = time.perf_counter()
    await service.briefing(["BTCUSDT"], "15m", True)
    elapsed = time.perf_counter() - started
    assert len(market.candle_calls) == calls
    assert elapsed < 1.5
    await service.close()
    await book.close()
