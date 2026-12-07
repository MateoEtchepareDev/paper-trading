"""F13 AC8: REST routes call application services only; they never reach storage, the exchange,
the sandbox or the MCP adapter, and the wiring module is not imported by them."""

from pathlib import Path

from test_architecture import find_violations

PACKAGE_DIR = Path(__file__).resolve().parents[1] / "src" / "papertrading"
REST_FORBIDDEN = [
    "papertrading.adapters.outbound",
    "papertrading.adapters.inbound.mcp",
    "papertrading.main",
    "sqlite3",
    "ccxt",
    "pyarrow",
    "pandas",
]


def test_rest_layer_uses_application_services_only() -> None:
    assert find_violations(PACKAGE_DIR, "adapters/inbound/rest", REST_FORBIDDEN) == []


def test_rest_routes_do_not_import_the_mcp_adapter() -> None:
    assert find_violations(PACKAGE_DIR, "adapters/inbound/rest/routes", REST_FORBIDDEN) == []
