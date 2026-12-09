"""F25 phase A tester: futures settings over REST (validation locations, admin auth), the run
positions route, and the MCP tools set_futures_mode and get_positions over the real protocol.

Hand values: the futures run is a 20x isolated long of 0.1 BTC at 50,000 (fee 5), left open,
with a flat mark. Its report: market futures, leverage 20, ISOLATED, ONE_WAY, one position."""

import asyncio
from dataclasses import replace
from pathlib import Path
from typing import Any

from application.f25_support import (
    NOW,
    TABLE_A,
    ScriptedSandbox,
    at,
    book,
    market_order,
    request,
    series,
)
from application.fakes import FakeClock, FakeSource, MemoryCandleStore, MemorySymbolStore
from domain.fixtures import BTCUSDT
from fastapi.testclient import TestClient
from rest_support import ADMIN_TOKEN, BASE_URL, make_services

from papertrading.adapters.outbound.market_data.fake_market import FakeFutures
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.settings_store import SqliteSettingsStore
from papertrading.application.futures_settings import FuturesSettingsService
from papertrading.application.market_data import MarketDataService
from papertrading.application.run_backtest import RunBacktest
from papertrading.main import create_app
from papertrading.services import Services

HEADERS = {
    "accept": "application/json, text/event-stream",
    "content-type": "application/json",
}
ADMIN = {"authorization": f"Bearer {ADMIN_TOKEN}"}
SETTINGS = "/api/futures/settings/BTCUSDT"


def futures_services(tmp_path: Path) -> Services:
    """The REST services with the F25 futures settings and a futures backtest over the offline
    futures data (flat marks, no funding) sharing the same run registry."""
    db_path = tmp_path / "db.sqlite"
    services = make_services(db_path)
    clock = FakeClock(NOW).__call__
    source = FakeSource({"BTCUSDT": BTCUSDT}, NOW)
    source.add("BTCUSDT", "1h", series())
    futures = FakeFutures(clock, marks={"BTCUSDT": series()}, funding={"BTCUSDT": []})
    market = MarketDataService(
        source, MemoryCandleStore(), MemorySymbolStore(), clock=clock, futures=futures
    )
    plan = {0: [market_order("BUY", "0.1")]}
    backtests = RunBacktest(
        market,
        ScriptedSandbox(at(plan)),
        services.registry,
        clock=clock,
        brackets=lambda: book(TABLE_A),
    )
    settings = FuturesSettingsService(SqliteSettingsStore(Database(db_path)), lambda: book(TABLE_A))
    return replace(services, market=market, backtests=backtests, futures_settings=settings)


def _rpc(api: TestClient, body: dict[str, Any], session: str | None) -> Any:
    headers = {**HEADERS, **({"mcp-session-id": session} if session else {})}
    response = api.post("/mcp/", json=body, headers=headers)
    assert response.status_code in (200, 202), response.text
    return response


def _session(api: TestClient) -> str | None:
    init = _rpc(
        api,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "0"},
            },
        },
        None,
    )
    session = init.headers.get("mcp-session-id")
    _rpc(api, {"jsonrpc": "2.0", "method": "notifications/initialized"}, session)
    return session


def _call(api: TestClient, session: str | None, rid: int, name: str, args: dict[str, Any]) -> Any:
    body = {
        "jsonrpc": "2.0",
        "id": rid,
        "method": "tools/call",
        "params": {"name": name, "arguments": args},
    }
    return _rpc(api, body, session).json()["result"]


def _run_futures(services: Services) -> str:
    record = asyncio.run(services.backtests.execute(request(leverage=20, margin_mode="ISOLATED")))
    return record.run_id


# GET and PUT /futures/settings/{symbol}
def test_get_settings_defaults_when_nothing_is_saved(tmp_path: Path) -> None:
    with TestClient(create_app(futures_services(tmp_path)), base_url=BASE_URL) as api:
        response = api.get(SETTINGS)

    assert response.status_code == 200
    assert response.json() == {
        "symbol": "BTCUSDT",
        "leverage": 1,
        "margin_mode": "ISOLATED",
        "position_mode": "ONE_WAY",
        "trigger_price_type": "LAST",
    }


def test_put_settings_saves_and_get_returns_them(tmp_path: Path) -> None:
    body = {
        "leverage": 20,
        "margin_mode": "CROSS",
        "position_mode": "HEDGE",
        "trigger_price_type": "MARK",
    }
    with TestClient(create_app(futures_services(tmp_path)), base_url=BASE_URL) as api:
        put = api.put(SETTINGS, json=body, headers=ADMIN)
        got = api.get(SETTINGS).json()

    assert put.status_code == 200
    assert put.json()["leverage"] == 20 and put.json()["margin_mode"] == "CROSS"
    assert got == {"symbol": "BTCUSDT", **body}


def test_put_settings_needs_the_admin_token(tmp_path: Path) -> None:
    with TestClient(create_app(futures_services(tmp_path)), base_url=BASE_URL) as api:
        response = api.put(SETTINGS, json={"leverage": 20})

    assert response.status_code in (401, 403)


def test_put_settings_leverage_above_the_bracket_limit_is_refused_with_its_location(
    tmp_path: Path,
) -> None:
    with TestClient(create_app(futures_services(tmp_path)), base_url=BASE_URL) as api:
        response = api.put(SETTINGS, json={"leverage": 126}, headers=ADMIN)

    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "invalid_request"
    assert error["details"]["location"] == "leverage"


def test_put_settings_bad_margin_mode_is_refused_with_its_location(tmp_path: Path) -> None:
    with TestClient(create_app(futures_services(tmp_path)), base_url=BASE_URL) as api:
        response = api.put(SETTINGS, json={"leverage": 2, "margin_mode": "FOO"}, headers=ADMIN)

    assert response.status_code == 400
    assert response.json()["error"]["details"]["location"] == "margin_mode"


def test_put_settings_non_integer_leverage_is_a_validation_error_with_its_location(
    tmp_path: Path,
) -> None:
    with TestClient(create_app(futures_services(tmp_path)), base_url=BASE_URL) as api:
        response = api.put(SETTINGS, json={"leverage": "abc"}, headers=ADMIN)

    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "invalid_request"
    assert error["details"]["location"] == "leverage"


def test_put_settings_missing_leverage_is_a_validation_error(tmp_path: Path) -> None:
    with TestClient(create_app(futures_services(tmp_path)), base_url=BASE_URL) as api:
        response = api.put(SETTINGS, json={"margin_mode": "CROSS"}, headers=ADMIN)

    assert response.status_code == 400
    assert response.json()["error"]["details"]["location"] == "leverage"


def test_put_settings_bad_trigger_type_is_refused_with_its_location(tmp_path: Path) -> None:
    with TestClient(create_app(futures_services(tmp_path)), base_url=BASE_URL) as api:
        response = api.put(
            SETTINGS,
            json={"leverage": 2, "trigger_price_type": "INDEX"},
            headers=ADMIN,
        )

    assert response.status_code == 400
    assert response.json()["error"]["details"]["location"] == "trigger_price_type"


# GET /runs/{id}/positions
def test_run_positions_reports_the_futures_settings_and_the_open_long(tmp_path: Path) -> None:
    services = futures_services(tmp_path)
    run_id = _run_futures(services)
    with TestClient(create_app(services), base_url=BASE_URL) as api:
        response = api.get(f"/api/runs/{run_id}/positions")

    assert response.status_code == 200
    report = response.json()
    assert report["market"] == "futures"
    assert report["leverage"] == 20 and report["margin_mode"] == "ISOLATED"
    assert report["position_mode"] == "ONE_WAY"
    assert len(report["positions"]) == 1
    assert report["liquidations"] == []
    assert report["funding_paid"] == 0.0


def test_run_positions_unknown_run_is_not_found(tmp_path: Path) -> None:
    with TestClient(create_app(futures_services(tmp_path)), base_url=BASE_URL) as api:
        response = api.get("/api/runs/no-such-run/positions")

    assert response.status_code == 404


# MCP: set_futures_mode and get_positions over the protocol
def test_mcp_set_futures_mode_then_get_positions_by_symbol(tmp_path: Path) -> None:
    services = futures_services(tmp_path)
    with TestClient(create_app(services), base_url=BASE_URL) as api:
        session = _session(api)
        listed = _rpc(api, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, session).json()
        names = {tool["name"] for tool in listed["result"]["tools"]}
        assert {"set_futures_mode", "get_positions"} <= names

        saved = _call(
            api,
            session,
            3,
            "set_futures_mode",
            {
                "symbol": "BTCUSDT",
                "leverage": 20,
                "margin_mode": "CROSS",
                "position_mode": "HEDGE",
                "trigger_price_type": "MARK",
            },
        )
        got = _call(api, session, 4, "get_positions", {"market": "futures", "symbol": "BTCUSDT"})

    assert saved["isError"] is False
    assert saved["content"][0]["text"] == (
        "BTCUSDT futures: 20x cross, hedge, trigger MARK; "
        "futures backtests that leave these out use them"
    )
    # Live positions need the live futures service, which this app does not run.
    assert got["isError"] is True
    assert (
        "futures_unavailable" in got["content"][0]["text"]
        or "not configured" in got["content"][0]["text"]
    )


def test_mcp_set_futures_mode_refuses_leverage_above_125(tmp_path: Path) -> None:
    with TestClient(create_app(futures_services(tmp_path)), base_url=BASE_URL) as api:
        session = _session(api)
        result = _call(
            api,
            session,
            2,
            "set_futures_mode",
            {"symbol": "BTCUSDT", "leverage": 200},
        )

    assert result["isError"] is True
    assert "leverage" in result["content"][0]["text"]


def test_mcp_get_positions_for_a_run_reports_its_futures_fields(tmp_path: Path) -> None:
    services = futures_services(tmp_path)
    run_id = _run_futures(services)
    with TestClient(create_app(services), base_url=BASE_URL) as api:
        session = _session(api)
        result = _call(api, session, 2, "get_positions", {"run_id": run_id})

    assert result["isError"] is False
    assert result["structuredContent"]["market"] == "futures"
    assert result["structuredContent"]["leverage"] == 20
    assert len(result["structuredContent"]["positions"]) == 1


def test_mcp_get_positions_needs_exactly_one_of_run_or_market(tmp_path: Path) -> None:
    with TestClient(create_app(futures_services(tmp_path)), base_url=BASE_URL) as api:
        session = _session(api)
        neither = _call(api, session, 2, "get_positions", {"symbol": "BTCUSDT"})
        both = _call(api, session, 3, "get_positions", {"run_id": "x", "market": "spot"})
        missing = _call(api, session, 4, "get_positions", {"run_id": "no-such-run"})

    assert neither["isError"] is True
    assert both["isError"] is True
    assert missing["isError"] is True
