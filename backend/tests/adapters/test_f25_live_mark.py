"""F25 B1: the live mark price stream. The parser reads Binance's raw fields (p, r, E), the ccxt
adapter pumps a fake Pro client, and the scripted stream drives the live futures service."""

import asyncio
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from application.f25_live_support import HOUR, OWNER, SYMBOL, T0, live, open_db, trade

from papertrading.adapters.outbound.market_data.ccxt_mark import CcxtMarkStream, parse_mark_update
from papertrading.adapters.outbound.market_data.fake_market import FakeMarkStream
from papertrading.application.ports import MarkUpdate
from papertrading.domain.errors import DomainError
from papertrading.domain.models import Side


def test_parse_reads_the_mark_rate_and_time_from_the_raw_fields() -> None:
    ticker = {"info": {"p": "50123.4", "r": "0.00010000", "E": 1800003600000}}
    update = parse_mark_update(SYMBOL, ticker)
    assert update == MarkUpdate(SYMBOL, Decimal("50123.4"), Decimal("0.0001"), 1800003600000)


def test_parse_without_a_mark_price_is_refused() -> None:
    with pytest.raises(DomainError):
        parse_mark_update(SYMBOL, {"info": {}})


class _FakeProClient:
    """Pro client stand-in: a market map and a queue of mark tickers, then a network error."""

    def __init__(self, tickers: list[dict[str, Any]]) -> None:
        self.markets_by_id = {SYMBOL: [{"symbol": "BTC/USDT:USDT"}]}
        self._tickers = list(tickers)
        self.closed = False

    async def load_markets(self) -> None:
        return None

    async def watch_mark_price(self, symbol: str) -> dict[str, Any]:
        assert symbol == "BTC/USDT:USDT"
        if not self._tickers:
            raise RuntimeError("socket closed")
        return self._tickers.pop(0)

    async def close(self) -> None:
        self.closed = True


def test_the_ccxt_stream_pushes_updates_and_closes_its_client() -> None:
    raw = [
        {"info": {"p": "50000", "r": "0.0001", "E": 1}},
        {"info": {"p": "50010", "r": "0.0001", "E": 2}},
    ]
    client = _FakeProClient(raw)

    async def run() -> list[MarkUpdate]:
        stream = CcxtMarkStream(lambda: client)
        await stream.subscribe(SYMBOL)
        seen: list[MarkUpdate] = []
        iterator = stream.updates().__aiter__()
        for _ in range(2):
            seen.append(await iterator.__anext__())
        await stream.close()
        return seen

    seen = asyncio.run(run())
    assert [u.mark for u in seen] == [Decimal("50000"), Decimal("50010")]
    assert client.closed


def test_scripted_marks_drive_the_live_futures_service(tmp_path: Path) -> None:
    # The scripted stream feeds the service: a 1 BTC long at 50,000 (10x isolated, fee 50).
    # 08:00 is charged from the 0.01% rate and the 50,000 mark before it: 5.00. 16:00 from the
    # 0.02% rate and the 51,000 mark before it: 10.20. Total 10,000 - 50 - 5 - 10.20 = 9,934.80.
    updates = [
        MarkUpdate(SYMBOL, Decimal("50000"), Decimal("0.0001"), T0 + HOUR),
        MarkUpdate(SYMBOL, Decimal("51000"), Decimal("0.0002"), T0 + 15 * HOUR),
        MarkUpdate(SYMBOL, Decimal("52000"), Decimal("0.0002"), T0 + 16 * HOUR + 60_000),
    ]
    feed = FakeMarkStream(updates)
    db = open_db(tmp_path / "t.db")
    futures = live(db)
    futures.deposit(OWNER, Decimal("10000"), T0)
    futures.set_leverage(OWNER, SYMBOL, 10, T0 + HOUR)
    trade(futures, Side.BUY, "1", "50000", T0 + HOUR)

    async def pump() -> None:
        await feed.subscribe(SYMBOL)
        async for update in feed.updates():
            futures.on_mark(update.symbol, update.mark, update.funding_rate, update.time)

    asyncio.run(pump())
    assert futures.account(OWNER).wallet.balance("USDT").total == Decimal("9934.8")
    db.close()


async def test_the_offline_app_mark_stream_follows_the_offline_price() -> None:
    # PT_FAKE_MARKET wires this stream, so the e2e Futures page has a mark and a funding rate:
    # each subscribed symbol's mark is the offline price at that instant, the rate 0.01%.
    from papertrading.adapters.outbound.market_data.fake_market import (
        LiveFakeMarkStream,
        price_at,
    )

    now = 1_767_225_600_000
    stream = LiveFakeMarkStream(lambda: now, interval_s=0.01)
    await stream.subscribe("BTCUSDT")
    await stream.subscribe("NOPEUSDT")  # unknown to the offline market: ignored
    updates = stream.updates()
    first = await anext(updates)
    await stream.close()
    assert first.symbol == "BTCUSDT"
    assert first.mark == price_at("BTCUSDT", now)
    assert str(first.funding_rate) == "0.0001"
    assert first.time == now
