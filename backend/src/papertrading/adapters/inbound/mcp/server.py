"""FastMCP server with Streamable HTTP. The app mounts its ASGI app at /mcp."""

from mcp.server.fastmcp import FastMCP

from papertrading.adapters.inbound.mcp.tools import BacktestTools

INSTRUCTIONS = (
    "Paper-trading backtests. Read get_guide first, then validate_strategy, then run_backtest. "
    "download_data fetches candles when they are missing."
)


def build_mcp_server(tools: BacktestTools) -> FastMCP:
    server = FastMCP(
        "paper-trading",
        instructions=INSTRUCTIONS,
        stateless_http=True,
        json_response=True,
        streamable_http_path="/",
    )
    tools.register(server)
    return server
