"""F26 B1 over REST and MCP: a TWAP placed, listed, followed to its sub-order, and cancelled, and a
refusal. Spot rig: best ask 100 and best bid 99 with 1 BTC each (the paper harness).

- TWAP 0.5 BTC over 600 s: WORKING, with one child (the first slice, 0.05, a market order) whose
  source is the algo (source_id "1").
- A duration of 100 s is refused with algo_limit (300 to 86,400 s).
- Cancel: CANCELLED, and the status filter then lists nothing as WORKING.
"""

import asyncio
import dataclasses
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest
from application.paper_support import Clock, book_event, make_book
from fastapi.testclient import TestClient
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import CallToolResult
from rest_support import BASE_URL, make_services

from papertrading.adapters.inbound.mcp.server import build_mcp_server
from papertrading.adapters.inbound.mcp.trading_tools import TradingTools
from papertrading.adapters.inbound.rest.security import allowed_names, mcp_transport_security
from papertrading.adapters.outbound.storage.algo_store import SqliteAlgoStore
from papertrading.adapters.outbound.storage.database import Database
from papertrading.application.algo_orders import AlgoService, Venues
from papertrading.application.algo_venues import SpotAlgoVenue
from papertrading.application.paper_book import PaperBook
from papertrading.application.trading import Trading
from papertrading.application.wallets import WalletService
from papertrading.main import build_tools, create_app
from papertrading.services import Services


async def _rig(tmp_path: Path, clock: Clock) -> tuple[PaperBook, AlgoService]:
    paper, _, _ = make_book(tmp_path / "paper.sqlite", clock)
    await paper.ensure_started()
    await paper.live.handle(book_event(clock.now, asks=[("100", "1")], bids=[("99", "1")]))
    algos = AlgoService(
        SqliteAlgoStore(Database(tmp_path / "algo.sqlite")),
        Venues(spot=SpotAlgoVenue(paper)),
        clock,
    )
    return paper, algos


@pytest.fixture
def rest(tmp_path: Path) -> Iterator[TestClient]:
    clock = Clock(1000)
    paper, algos = asyncio.run(_rig(tmp_path, clock))
    base = make_services(tmp_path / "db.sqlite")
    services: Services = dataclasses.replace(
        base,
        paper=paper,
        trading=Trading(paper),
        wallets=WalletService(paper),
        algos=algos,
    )
    with TestClient(create_app(services), base_url=BASE_URL) as client:
        yield client


def test_twap_over_rest_is_placed_listed_followed_and_cancelled(rest: TestClient) -> None:
    placed = rest.post(
        "/api/algo-orders",
        json={
            "symbol": "BTCUSDT",
            "side": "BUY",
            "kind": "TWAP",
            "quantity": "0.5",
            "duration_s": 600,
        },
    )
    assert placed.status_code == 200, placed.text
    assert placed.json()["status"] == "WORKING"
    assert len(placed.json()["children"]) == 1

    listed = rest.get("/api/algo-orders", params={"status": "WORKING"}).json()
    assert [row["algo_id"] for row in listed] == [1]

    subs = rest.get("/api/algo-orders/1/orders").json()
    assert len(subs) == 1
    assert subs[0]["source"] == "algo" and subs[0]["source_id"] == "1"
    assert subs[0]["orig_qty"] in ("0.05", "0.05000")

    cancelled = rest.delete("/api/algo-orders/1")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "CANCELLED"
    assert rest.get("/api/algo-orders", params={"status": "WORKING"}).json() == []


def test_a_duration_under_5_minutes_is_refused_over_rest(rest: TestClient) -> None:
    refused = rest.post(
        "/api/algo-orders",
        json={
            "symbol": "BTCUSDT",
            "side": "BUY",
            "kind": "TWAP",
            "quantity": "0.5",
            "duration_s": 100,
        },
    )
    assert refused.status_code == 400
    assert "algo_limit" in refused.text


async def test_place_and_cancel_algo_order_over_mcp(tmp_path: Path) -> None:
    clock = Clock(1000)
    paper, algos = await _rig(tmp_path, clock)
    base = make_services(tmp_path / "db.sqlite")
    services: Services = replace(
        base, paper=paper, trading=Trading(paper), wallets=WalletService(paper), algos=algos
    )
    tools = TradingTools(Trading(paper), WalletService(paper), None, algos)
    server = build_mcp_server(
        build_tools(services), mcp_transport_security(allowed_names(())), tools
    )
    async with create_connected_server_and_client_session(server) as client:
        names = {tool.name for tool in (await client.list_tools()).tools}
        assert {"place_algo_order", "cancel_algo_order"} <= names
        placed = cast(
            CallToolResult,
            await client.call_tool(
                "place_algo_order",
                {
                    "symbol": "BTCUSDT",
                    "side": "BUY",
                    "kind": "TWAP",
                    "quantity": "0.5",
                    "duration_s": 600,
                },
            ),
        )
        assert "WORKING" in _text(placed)
        cancelled = cast(
            CallToolResult, await client.call_tool("cancel_algo_order", {"algo_id": 1})
        )
        assert "CANCELLED" in _text(cancelled)
    await paper.close()


def _text(result: CallToolResult) -> str:
    return "\n".join(getattr(block, "text", "") for block in result.content)
