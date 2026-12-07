"""FastMCP server with Streamable HTTP. The app mounts its ASGI app at /mcp."""

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from papertrading.adapters.inbound.mcp.tools import BacktestTools

INSTRUCTIONS = (
    "Paper-trading backtests. Read get_guide first, then validate_strategy, then run_backtest. "
    "download_data fetches candles when they are missing."
)


def build_mcp_server(
    tools: BacktestTools, transport_security: TransportSecuritySettings | None = None
) -> FastMCP:
    server = FastMCP(
        "paper-trading",
        instructions=INSTRUCTIONS,
        stateless_http=True,
        json_response=True,
        streamable_http_path="/",
        transport_security=transport_security,
    )
    tools.register(server)
    return server
