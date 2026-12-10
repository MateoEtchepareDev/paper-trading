"""F26 A1 through the MCP protocol: place_order_list places an OTO and refuses an OTOCO."""

from adapters.test_f15_mcp import call, paper_server, text_of
from application.paper_support import book_event
from application.paper_support import trade as paper_trade

from papertrading.domain.models import Side


async def test_place_order_list_oto_then_its_pending_leg_is_open(tmp_path) -> None:  # type: ignore[no-untyped-def]
    server, book = paper_server(tmp_path)
    await book.ensure_started()
    await book.live.handle(book_event(1000, asks=[("101", "1")], bids=[("95", "1")]))
    placed = await call(
        server,
        "place_order_list",
        {
            "symbol": "BTCUSDT",
            "side": "BUY",
            "list_type": "OTO",
            "working_quantity": "1",
            "working_price": "100",
            "pending_quantity": "0.999",
            "pending_type": "LIMIT_MAKER",
            "pending_price": "110",
        },
    )
    assert not placed.isError, text_of(placed)
    # The working order is NEW; its pending leg is listed as PENDING_NEW until the fill.
    assert [o["status"] for o in (placed.structuredContent or {})["orders"]] == [
        "NEW",
        "PENDING_NEW",
    ]

    await book.live.handle(paper_trade(1100, "99", "1", Side.SELL, tid="t1"))
    opened = await call(server, "get_orders", {"status": "open"})
    rows = (opened.structuredContent or {})["orders"]
    assert [(r["type"], r["side"], r["status"]) for r in rows] == [("LIMIT_MAKER", "SELL", "NEW")]

    refused = await call(
        server,
        "place_order_list",
        {
            "symbol": "BTCUSDT",
            "side": "BUY",
            "list_type": "OTOCO",
            "working_quantity": "1",
            "working_price": "100",
            "pending_quantity": "0.999",
            "pending_above_type": "LIMIT_MAKER",
            "pending_above_price": "110",
        },
    )
    assert refused.isError
    assert "pending_below_type" in text_of(refused)
    await book.close()
