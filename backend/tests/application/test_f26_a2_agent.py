"""F26 A1 gap: an agent session places an OTOCO through its tool path. The session's limits check
all three legs, and a refusal is journaled as a refused event.

Hand numbers: the budget is 200 USDT and max_order_pct is 30, so one order may be worth at most 60
USDT, and a limit may sit at most 5% from the last price (100). The working BUY 0.5 @ 98 is 49
(it rests: the book's best ask is above it);
the above SELL LIMIT_MAKER 0.5 @ 104 is 52; the below STOP_LOSS SELL 0.5 stop 96 is 48. All three
pass. A below leg of 0.7 with stop 96 is 67.2 and is refused, and nothing is placed.
"""

from decimal import Decimal
from pathlib import Path

import pytest

from application.f31_support import SYMBOL, build, request
from papertrading.domain.errors import DomainError
from papertrading.domain.models import OrderRequest, OrderStatus, OrderType, Side, TimeInForce

D = Decimal


def leg(side: Side, kind: OrderType, qty: str, **extra: object) -> OrderRequest:
    return OrderRequest(
        symbol=SYMBOL,
        side=side,
        type=kind,
        quantity=D(qty),
        **extra,  # type: ignore[arg-type]
    )


async def test_an_agent_otoco_places_all_three_legs_within_its_limits(tmp_path: Path) -> None:
    h = await build(tmp_path)
    try:
        view = await h.agents.start(request("200"))
        agent_id = view.record.config.agent_id
        await h.tick(600)
        working = leg(
            Side.BUY, OrderType.LIMIT, "0.5", price=D("98"), time_in_force=TimeInForce.GTC
        )
        above = leg(Side.SELL, OrderType.LIMIT_MAKER, "0.5", price=D("104"))
        below = leg(Side.SELL, OrderType.STOP_LOSS, "0.5", stop_price=D("96"))
        legs = await h.agents.place_list(agent_id, working, (above, below))

        assert [o.status for o in legs] == [
            OrderStatus.NEW,
            OrderStatus.PENDING_NEW,
            OrderStatus.PENDING_NEW,
        ]
        assert [o.source_id for o in legs] == [agent_id, agent_id, agent_id]
    finally:
        await h.close()


async def test_an_otoco_leg_over_the_order_limit_is_refused_whole_and_journaled(
    tmp_path: Path,
) -> None:
    h = await build(tmp_path)
    try:
        view = await h.agents.start(request("200"))
        agent_id = view.record.config.agent_id
        await h.tick(600)
        working = leg(
            Side.BUY, OrderType.LIMIT, "0.5", price=D("98"), time_in_force=TimeInForce.GTC
        )
        above = leg(Side.SELL, OrderType.LIMIT_MAKER, "0.5", price=D("104"))
        below = leg(Side.SELL, OrderType.STOP_LOSS, "0.7", stop_price=D("96"))
        with pytest.raises(DomainError) as refused:
            await h.agents.place_list(agent_id, working, (above, below))
        assert refused.value.info.details["limit"] == "max_order_pct"

        assert (await h.agents.view(agent_id)).record.state.open_refusals
        events = await h.agents.events(agent_id)
        assert any(e.kind == "refused" and e.detail.startswith("max_order_pct") for e in events)
        assert await h.agents.orders(agent_id, "open", None, 50, 0) == []
    finally:
        await h.close()
