"""F27 bar replay over REST and MCP (AC7): the same script through both surfaces gives the same
balances, cursor and equity at each step, and the same kind of saved run.

Hand numbers as in test_f27_replay: a limit buy of 0.1 BTC at 60,000 placed at b3 fills on b4 for
0.0999 BTC kept (fee 0.0001 BTC); equity at the b4 close is 4,000 + 0.0999 x 60,600 = 10,053.94.
"""

from pathlib import Path
from typing import Any, cast

from application.f27_support import END, SYMBOL, T0, build_rig, services_for
from fastapi.testclient import TestClient
from mcp.shared.memory import create_connected_server_and_client_session
from rest_support import BASE_URL

from papertrading.adapters.inbound.mcp.replay_tools import ReplayTools
from papertrading.adapters.inbound.mcp.server import build_mcp_server
from papertrading.adapters.inbound.rest.security import allowed_names, mcp_transport_security
from papertrading.main import build_tools, create_app

HOUR = 3_600_000


def at(bar_number: int) -> int:
    return T0 + (bar_number - 1) * HOUR


BUY = {
    "symbol": SYMBOL,
    "side": "BUY",
    "type": "LIMIT",
    "quantity": "0.1",
    "price": "60000",
    "time_in_force": "GTC",
}


def _snapshot(body: dict[str, Any]) -> dict[str, Any]:
    """The fields both surfaces must agree on at each step."""
    return {
        "revealed": body["revealed"],
        "balances": body["balances"],
        "equity": body["equity"],
        "fills": body["fills"],
        "open_orders": len(body["open_orders"]),
    }


async def test_rest_drives_the_replay_refuses_a_rewind_and_saves_the_run(tmp_path: Path) -> None:
    rig = await build_rig(tmp_path / "db.sqlite")
    with TestClient(create_app(services_for(rig)), base_url=BASE_URL) as client:
        started = client.post(
            "/api/replay",
            json={
                "symbol": SYMBOL,
                "timeframe": "1h",
                "start": T0,
                "end": END,
                "initial_quote": 10000,
                "at": at(3),
            },
        )
        assert started.status_code == 200, started.text
        replay_id = started.json()["replay_id"]
        assert started.json()["revealed"] == 3
        bars = client.get(f"/api/replay/{replay_id}/bars?limit=200&indicators=sma3")
        assert bars.json()["indicators"] == {"sma3": 60200.0}
        rewind = client.post(f"/api/replay/{replay_id}/jump", json={"time": at(2)})
        assert rewind.status_code >= 400
        assert "replay.rewind" in rewind.text
        placed = client.post(f"/api/replay/{replay_id}/orders", json=BUY)
        assert placed.status_code == 200, placed.text
        stepped = client.post(f"/api/replay/{replay_id}/step", json={"n": 1}).json()
        assert stepped["fills"] == 1
        assert {"asset": "BTC", "free": "0.0999", "locked": "0"} in stepped["balances"]
        assert stepped["equity"] == "10053.94"
        stopped = client.post(f"/api/replay/{replay_id}/stop")
        assert stopped.status_code == 200, stopped.text
        assert stopped.json()["run"]["kind"] == "replay"
        after = client.post(f"/api/replay/{replay_id}/step", json={"n": 1})
        assert "replay.closed" in after.text


async def test_mcp_and_rest_give_the_same_numbers_at_each_step(tmp_path: Path) -> None:
    rig = await build_rig(tmp_path / "db.sqlite")
    services = services_for(rig)
    assert services.replay is not None
    server = build_mcp_server(
        build_tools(services),
        mcp_transport_security(allowed_names(())),
        replay=ReplayTools(services.replay),
    )
    start_args = {
        "symbol": SYMBOL,
        "timeframe": "1h",
        "start": T0,
        "end": END,
        "initial_quote": 10000.0,
        "at": at(3),
    }
    mcp_steps: list[dict[str, Any]] = []
    async with create_connected_server_and_client_session(server) as client:
        names = {tool.name for tool in (await client.list_tools()).tools}
        assert {"replay_start", "replay_stop"} <= names
        started = await client.call_tool("replay_start", start_args)
        assert not started.isError, started.content
        replay_id = cast(dict[str, Any], started.structuredContent)["replay_id"]
        mcp_steps.append(cast(dict[str, Any], started.structuredContent))
        placed = await client.call_tool(
            "replay_place_order", {"replay_id": replay_id, "order": BUY}
        )
        assert not placed.isError, placed.content
        mcp_steps.append(cast(dict[str, Any], placed.structuredContent)["replay"])
        stepped = await client.call_tool("replay_step", {"replay_id": replay_id, "n": 1})
        mcp_steps.append(cast(dict[str, Any], stepped.structuredContent))
        stopped = await client.call_tool("replay_stop", {"replay_id": replay_id})
        assert not stopped.isError, stopped.content
        run = cast(dict[str, Any], stopped.structuredContent)["run"]
        assert run["kind"] == "replay"

    with TestClient(
        create_app(services_for(await build_rig(tmp_path / "rest.sqlite"))), base_url=BASE_URL
    ) as rest:
        rest_started = rest.post(
            "/api/replay",
            json={**start_args, "initial_quote": 10000},
        ).json()
        rest_id = rest_started["replay_id"]
        rest_placed = rest.post(f"/api/replay/{rest_id}/orders", json=BUY).json()
        rest_stepped = rest.post(f"/api/replay/{rest_id}/step", json={"n": 1}).json()
        rest_stopped = rest.post(f"/api/replay/{rest_id}/stop").json()
    rest_steps = [rest_started, rest_placed["replay"], rest_stepped]
    for mine, theirs in zip(mcp_steps, rest_steps, strict=True):
        assert _snapshot(mine) == _snapshot(theirs)
    assert mcp_steps[-1]["fills"] == 1
    assert mcp_steps[-1]["balances"] == [
        {"asset": "BTC", "free": "0.0999", "locked": "0"},
        {"asset": "USDT", "free": "4000", "locked": "0"},
    ]
    assert rest_stopped["run"]["kind"] == run["kind"]


async def test_rest_fills_route_lists_only_fills_up_to_the_cursor(tmp_path: Path) -> None:
    rig = await build_rig(tmp_path / "db.sqlite")
    with TestClient(create_app(services_for(rig)), base_url=BASE_URL) as client:
        started = client.post(
            "/api/replay",
            json={
                "symbol": SYMBOL,
                "timeframe": "1h",
                "start": T0,
                "end": END,
                "initial_quote": 10000,
                "at": at(3),
            },
        ).json()
        replay_id = started["replay_id"]
        placed = client.post(f"/api/replay/{replay_id}/orders", json=BUY).json()
        assert client.get(f"/api/replay/{replay_id}/fills").json()["fills"] == []
        client.post(f"/api/replay/{replay_id}/step", json={"n": 1})
        body = client.get(f"/api/replay/{replay_id}/fills").json()
        assert body["revealed"] == 4
        assert body["time"] == at(4)
        assert [
            (f["time"], f["side"], f["quantity"], f["price"], f["fee"], f["fee_asset"])
            for f in body["fills"]
        ] == [(at(4), "BUY", "0.1", "60000", "0.0001", "BTC")]
        assert body["fills"][0]["order_id"] == placed["order"]["order_id"]
