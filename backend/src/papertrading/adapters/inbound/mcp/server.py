"""FastMCP server with Streamable HTTP. The app mounts its ASGI app at /mcp."""

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.types import ASGIApp, Receive, Scope, Send

from papertrading.adapters.inbound.mcp.agent_tools import AgentTools, BriefingTools
from papertrading.adapters.inbound.mcp.bot_tools import BotTools
from papertrading.adapters.inbound.mcp.event_tools import EventTools
from papertrading.adapters.inbound.mcp.live_tools import LiveTools
from papertrading.adapters.inbound.mcp.margin_tools import MarginTools
from papertrading.adapters.inbound.mcp.replay_tools import ReplayTools
from papertrading.adapters.inbound.mcp.sweep_tools import SweepTools
from papertrading.adapters.inbound.mcp.tools import BacktestTools
from papertrading.adapters.inbound.mcp.trading_tools import TradingTools

INSTRUCTIONS = (
    "Paper-trading backtests and a virtual Binance spot account. Read get_guide first, then "
    "validate_strategy, then run_backtest. download_data fetches candles when they are missing. "
    "get_market shows prices and the book; place_order trades the paper wallet. start_live runs "
    "a saved strategy on live prices with virtual money; get_live and stop_live watch and stop "
    "it. start_agent gives the LLM its own budget and "
    "limits: read get_briefing(agent_id) and get_agent, trade with agent_id, and log_decision."
)


class SlashlessMcp:
    """Sends a request for /mcp to /mcp/, where the Streamable HTTP endpoint is mounted."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] == "/mcp":
            scope = {**scope, "path": "/mcp/", "raw_path": b"/mcp/"}
        await self._app(scope, receive, send)


def build_mcp_server(
    tools: BacktestTools,
    transport_security: TransportSecuritySettings | None = None,
    trading: TradingTools | None = None,
    live: LiveTools | None = None,
    events: EventTools | None = None,
    briefing: BriefingTools | None = None,
    agents: AgentTools | None = None,
    bots: BotTools | None = None,
    sweeps: SweepTools | None = None,
    replay: ReplayTools | None = None,
    margin: MarginTools | None = None,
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
    if trading is not None:
        trading.register(server)
    if live is not None:
        live.register(server)
    if events is not None:
        events.register(server)
    if briefing is not None:
        briefing.register(server)
    if agents is not None:
        agents.register(server)
    if sweeps is not None:
        sweeps.register(server)
    if bots is not None:
        bots.register(server)
    if replay is not None:
        replay.register(server)
    if margin is not None:
        margin.register(server)
    return server
