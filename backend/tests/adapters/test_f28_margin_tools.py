"""F28 phase A: the four margin MCP tools over a real journal and a spot wallet. Hand numbers:
100 USDT in the margin account; a 1,000 borrow gives level (100 + 1,000) / 1,000 = 1.1, at or
under the margin call of 1.3, so it is refused. A repay with nothing owed is refused."""

from decimal import Decimal
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session

from papertrading.adapters.inbound.mcp.margin_tools import MarginTools
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.margin_journal import SqliteMarginJournal
from papertrading.application.margin import MarginService
from papertrading.domain.exchange.margin_rules import default_margin_rules
from papertrading.domain.exchange.wallet import Wallets

NAMES = {"get_margin_account", "transfer_margin", "borrow", "repay"}


class FakeSpot:
    def __init__(self) -> None:
        self.wallets = Wallets({"USDT": Decimal("500")})

    async def ensure_started(self) -> None:
        return None

    def write(self, kind: str, mutate: object) -> None:
        assert callable(mutate)
        mutate()

    def reload(self) -> None:
        return None


def server_for(tmp_path: Path, spot: FakeSpot) -> FastMCP:
    db = Database(tmp_path / "margin.sqlite")
    service = MarginService(
        SqliteMarginJournal(db),
        spot,  # pyright: ignore[reportArgumentType]
        db.transaction,
        default_margin_rules,
        lambda asset: Decimal("1") if asset == "USDT" else None,
        lambda: 1_700_000_000_000,
    )
    server = FastMCP("margin-test")
    MarginTools(service).register(server)
    return server


async def test_four_margin_tools_are_registered(tmp_path: Path) -> None:
    server = server_for(tmp_path, FakeSpot())
    async with create_connected_server_and_client_session(server) as client:
        names = {tool.name for tool in (await client.list_tools()).tools}
    assert names == NAMES


async def test_transfer_then_refused_borrow_and_repay(tmp_path: Path) -> None:
    spot = FakeSpot()
    server = server_for(tmp_path, spot)
    async with create_connected_server_and_client_session(server) as client:
        view = await client.call_tool("get_margin_account", {})
        assert view.structuredContent == {"owner": "cross", "open": False, "mode": "CROSS"}

        moved = await client.call_tool(
            "transfer_margin",
            {"asset": "usdt", "amount": "100", "direction": "to_margin"},
        )
        assert not moved.isError
        assert moved.structuredContent is not None
        assert moved.structuredContent["collateral"] == {"USDT": "100"}
        assert spot.wallets.spot.balance("USDT").free == Decimal("400")

        refused = await client.call_tool("borrow", {"asset": "USDT", "amount": "1000"})
        assert refused.isError

        nothing = await client.call_tool("repay", {"asset": "USDT", "amount": "1"})
        assert nothing.isError
