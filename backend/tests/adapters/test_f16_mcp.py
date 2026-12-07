"""F16 MCP tools: start_live, get_live and stop_live report errors with hints and never block.

The full start-to-stop path is covered by the application tests (fake candles) and the network
and LLM tests (real candles)."""

from pathlib import Path

from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import CallToolResult, TextContent
from test_f15_mcp import paper_server


def text_of(result: CallToolResult) -> str:
    first = result.content[0]
    assert isinstance(first, TextContent)
    return first.text


async def test_get_live_says_there_are_no_runs(tmp_path: Path) -> None:
    server, book = paper_server(tmp_path)
    async with create_connected_server_and_client_session(server) as client:
        result = await client.call_tool("get_live", {})
    assert text_of(result) == "no live runs; start one with start_live"
    await book.close()


async def test_start_live_without_candles_is_a_tool_error_with_a_hint(tmp_path: Path) -> None:
    server, book = paper_server(tmp_path)
    arguments = {"symbol": "BTCUSDT", "timeframe": "1m", "quote": "50", "code": "x = 1"}
    async with create_connected_server_and_client_session(server) as client:
        result = await client.call_tool("start_live", arguments)
    assert result.isError
    assert "retry in a few seconds" in text_of(result)
    await book.close()


async def test_stop_live_unknown_run_is_a_tool_error(tmp_path: Path) -> None:
    server, book = paper_server(tmp_path)
    async with create_connected_server_and_client_session(server) as client:
        result = await client.call_tool("stop_live", {"run_id": "L-nope"})
    assert result.isError
    assert "No live run L-nope" in text_of(result)
    await book.close()
