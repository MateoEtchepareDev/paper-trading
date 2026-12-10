"""F28 phase B: the funding arbitrage backtest through BotService, on scripted candles (by hand)."""

from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast

import pytest

from papertrading.application.bots import BotService
from papertrading.application.market_data import MarketDataService
from papertrading.bots.params import FUNDING_ARB, BotParamsError, validate_bot_params
from papertrading.domain.engine.settings import FundingPoint
from papertrading.domain.errors import DomainError
from papertrading.domain.models import Candle

HOUR = 3_600_000
EIGHT = 8 * HOUR
START = 72 * HOUR  # three days of funding (nine periods) are stored before the start
D = Decimal


def bar(t: int, close: float) -> Candle:
    return Candle(t=t, o=close, h=close, l=close, c=close, v=1.0)


class FakeMarket:
    """The market calls the funding backtest makes, over lists in memory."""

    def __init__(
        self, spot: list[Candle], marks: list[Candle], funding: list[FundingPoint]
    ) -> None:
        self._spot = spot
        self._marks = marks
        self._funding = funding

    async def symbol_info(self, symbol: str) -> Any:
        return SimpleNamespace(lot_size=SimpleNamespace(step_size=D("0.001")))

    async def download(self, symbol: str, timeframe: str, start: int, end: int) -> Any:
        return SimpleNamespace(warnings=[])

    def load(self, symbol: str, timeframe: str, start: int, end: int) -> Any:
        return SimpleNamespace(candles=[c for c in self._spot if start <= c.t < end])

    async def download_mark(self, symbol: str, timeframe: str, start: int, end: int) -> None:
        return None

    def load_mark(self, symbol: str, timeframe: str, start: int, end: int) -> Any:
        return SimpleNamespace(candles=[c for c in self._marks if start <= c.t < end])

    async def download_funding(self, symbol: str, start: int, end: int) -> None:
        return None

    def load_funding(self, symbol: str, start: int, end: int) -> tuple[list[FundingPoint], str]:
        return [p for p in self._funding if start <= p.time < end], "fp"


def service(market: FakeMarket) -> BotService:
    return BotService(
        cast(Any, None),
        cast(Any, None),
        None,
        cast(MarketDataService, market),
        None,
        None,
    )


def scripted_market(marks_flat: bool = True) -> FakeMarket:
    bars = [START + k * HOUR for k in range(9)]  # 72h to 80h, hourly
    spot = [bar(t, 50000.0) for t in bars]
    marks = [bar(t, 50000.0) for t in bars] if marks_flat else []
    funding = [FundingPoint(k * EIGHT, D("0.0001")) for k in range(9)]  # 0h to 64h
    funding += [FundingPoint(START, D("0.0001")), FundingPoint(START + EIGHT, D("0.0001"))]
    return FakeMarket(spot, marks, funding)


RAW = {"symbol": "BTCUSDT", "investment": "1000"}


def test_b1_settings_are_checked_and_defaults_filled() -> None:
    values = validate_bot_params(FUNDING_ARB, {"symbol": "BTCUSDT", "investment": "1000"})
    assert values["buffer_pct"] == D("10")
    assert values["leverage"] == 2
    with pytest.raises(BotParamsError) as leverage:
        validate_bot_params(FUNDING_ARB, {"symbol": "BTCUSDT", "investment": "1", "leverage": 25})
    assert {e.field for e in leverage.value.errors} == {"leverage"}
    with pytest.raises(BotParamsError) as symbol:
        validate_bot_params(FUNDING_ARB, {"symbol": "btceur", "investment": "1"})
    assert {e.field for e in symbol.value.errors} == {"symbol"}


async def test_b1_backtest_is_the_simulator_on_scripted_candles() -> None:
    # Positive 3-day rate (9 x 0.01%), open at 72h (flat price, no spread), one funding at 80h.
    # 900 deployed: 0.018 BTC. Fees 1.35. Funding 0.09. Equity 1,000 - 1.35 + 0.09 = 998.74.
    result = await service(scripted_market()).funding_arb_backtest(RAW, START, START + 8 * HOUR + 1)
    assert result.state == "open"
    assert result.periods == 1
    assert result.numbers is not None
    assert result.numbers.funding_collected == D("0.09")
    assert result.numbers.fees == D("1.35")
    assert result.numbers.net == D("-1.26")
    assert result.equity == D("998.74")


async def test_b1_backtest_without_marks_is_refused_with_no_data() -> None:
    market = scripted_market(marks_flat=False)
    with pytest.raises(DomainError) as caught:
        await service(market).funding_arb_backtest(RAW, START, START + 8 * HOUR + 1)
    assert caught.value.info.code == "no_data"
