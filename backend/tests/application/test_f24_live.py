"""F24 AC4: live runs on a Yahoo symbol are refused with live_unavailable and the Yahoo hint."""

from pathlib import Path

import pytest

from application.test_f16_live import build, request
from papertrading.domain.errors import DomainError
from papertrading.domain.market.stocks import LIVE_HINT, seed_symbols


async def test_ac4_a_live_run_on_a_yahoo_symbol_is_refused(tmp_path: Path) -> None:
    h = await build(tmp_path)
    try:
        # The paper book lists the Yahoo symbols as the market does (venue yahoo).
        await h.control._ready()
        h.paper.symbols["SPY"] = seed_symbols()["SPY"]

        with pytest.raises(DomainError) as raised:
            await h.control.start(request(symbol="SPY"))

        assert raised.value.info.code == "live_unavailable"
        assert raised.value.info.hint == LIVE_HINT
    finally:
        await h.close()
