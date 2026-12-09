"""F25 phase B over REST: a futures agent session started with market futures, funded from the
futures wallet, and the person's close of its leftover positions after a stop (admin only).

Hand numbers: the futures wallet holds 1,000 USDT and the session is funded 1,000 at 5x. The book
and the mark are 100. A market buy of 50 fills at 100: margin 50 x 100 / 5 = 1,000, all locked.
stop(close=False) keeps the leg open, so nothing is released (released {}). The bid and the mark
move to 110. The close sells 50 at 110 (reduce-only): realised 50 x (110 - 100) = 500. The margin
1,000 comes back with it, so the release is 1,000 + 500 = 1,500 to the futures wallet."""

from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
from application.f25_match_support import NoHistory, ScriptedStream
from application.f25_support import TABLE_A
from application.f25_support import book as bracket_book
from application.f31_support import SYMBOL, Harness, build
from application.paper_support import ZERO_FEES
from domain.fixtures import BTCUSDT
from rest_support import ADMIN_TOKEN, BASE_URL, make_services

from papertrading.adapters.outbound.market_data.fake_market import FakeMarkStream
from papertrading.adapters.outbound.storage.futures_journal import SqliteFuturesJournal
from papertrading.application.futures_matching import FuturesLive
from papertrading.application.ports import MarkUpdate
from papertrading.domain.exchange.book import OrderBook
from papertrading.domain.models import OrderRequest, OrderType, Side
from papertrading.main import create_app

D = Decimal
ADMIN = {"authorization": f"Bearer {ADMIN_TOKEN}"}
API = "/api/agents"


def _futures(h: Harness) -> FuturesLive:
    async def symbols() -> dict[str, Any]:
        return {SYMBOL: BTCUSDT}

    return FuturesLive(
        SqliteFuturesJournal(h.db),
        symbols,  # pyright: ignore[reportArgumentType]
        lambda: bracket_book(TABLE_A),
        ScriptedStream,
        FakeMarkStream([]),
        NoHistory(),
        h.paper.wallets,
        h.clock,
        fees=ZERO_FEES,
    )


async def _quote(fut: FuturesLive, h: Harness, price: str) -> None:
    levels = ((D(price), D("1000")),)
    await fut.service.handle(OrderBook(SYMBOL, h.clock.now, levels, levels))
    fut.service.on_mark(MarkUpdate(SYMBOL, D(price), D("0"), h.clock.now))


async def test_rest_starts_a_futures_session_and_closes_it_after_a_stop(tmp_path: Path) -> None:
    h = await build(tmp_path)
    fut = _futures(h)
    await fut.start()
    h.agents.attach_futures(fut)
    h.paper.wallets.futures.credit("USDT", D("1000"))
    services = replace(make_services(tmp_path / "rest.sqlite"), agents=h.agents)
    transport = httpx.ASGITransport(app=create_app(services))
    try:
        async with httpx.AsyncClient(transport=transport, base_url=BASE_URL) as http:
            started = await http.post(
                API,
                json={
                    "symbols": [SYMBOL],
                    "quote": "1000",
                    "timeframe": "1m",
                    "market": "futures",
                },
            )
            assert started.status_code == 200, started.text
            body = started.json()
            agent_id = body["agent_id"]
            key = f"agent:{agent_id}"
            assert body["status"] == "running"
            assert body["budget"] == "1000"
            assert h.paper.wallets.futures.balance("USDT").free == D("0")

            fut.service.set_leverage(key, SYMBOL, 5)
            await _quote(fut, h, "100")
            await fut.service.place(
                key, OrderRequest(SYMBOL, Side.BUY, OrderType.MARKET, quantity=D("50"))
            )
            assert fut.service.account(key).wallet.balance("USDT").locked == D("1000")

            stopped = await http.post(f"{API}/{agent_id}/stop", json={"close": False})
            assert stopped.status_code == 200, stopped.text
            assert stopped.json()["agent"]["status"] == "stopped"
            assert stopped.json()["released"] == {}
            assert len(fut.service.position_views(key)) == 1

            await _quote(fut, h, "110")
            denied = await http.post(f"{API}/{agent_id}/futures/close")
            assert denied.status_code in (401, 403)

            closed = await http.post(f"{API}/{agent_id}/futures/close", headers=ADMIN)
            assert closed.status_code == 200, closed.text
            result = closed.json()
            assert result["agent"]["status"] == "stopped"
            assert result["released"] == {"USDT": "1500"}
            assert fut.service.account(key).positions() == []
            assert h.paper.wallets.futures.balance("USDT").free == D("1500")
            assert h.paper.wallets.futures.balance("USDT").locked == D("0")
    finally:
        await fut.close()
        await h.close()
