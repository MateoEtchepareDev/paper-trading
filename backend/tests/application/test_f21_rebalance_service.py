"""F21 AC1 and AC4, service part: Rebalancing parameters, the preview numbers and the start as an
agent session, through BotService (the same path the MCP tools and REST routes use)."""

from decimal import Decimal
from pathlib import Path

import pytest
from domain.fixtures import BTCUSDT

from application.f21_rebalance_support import build, setup_request
from papertrading.application.bots import BotService
from papertrading.application.ports import Ticker
from papertrading.application.tickers import TickerService
from papertrading.bots.params import REBALANCE, BotParamsError, validate_bot_params
from papertrading.domain.agent.session import DRIVER_REBALANCE
from papertrading.domain.errors import DomainError

D = Decimal
COINS = [
    {"coin": "BTC", "allocation": "50"},
    {"coin": "ETH", "allocation": "30"},
    {"coin": "BNB", "allocation": "20"},
]
RAW = {
    "investment": "1000",
    "coins": COINS,
    "trigger_type": "time",
    "interval": "1d",
    "threshold": "5",
}


class FakeMarket:
    """The symbol rules the preview needs: BTCUSDT's rules for every coin, with BNB's lot step."""

    async def symbol_info(self, symbol: str) -> object:
        from application.f21_rebalance_support import INFOS

        return INFOS[symbol]


def test_the_rebalance_settings_are_checked_with_field_errors() -> None:
    with pytest.raises(BotParamsError) as too_many:
        validate_bot_params(
            REBALANCE,
            {**RAW, "coins": [{"coin": f"C{i}", "allocation": "9"} for i in range(11)]},
        )
    assert "11 coins" in too_many.value.info.message

    with pytest.raises(BotParamsError) as sums:
        validate_bot_params(
            REBALANCE,
            {
                **RAW,
                "coins": [{"coin": "BTC", "allocation": "50"}, {"coin": "ETH", "allocation": "49"}],
            },
        )
    assert "sum to 99" in sums.value.info.message

    with pytest.raises(BotParamsError) as threshold:
        validate_bot_params(REBALANCE, {**RAW, "threshold": "3"})
    assert "threshold" in threshold.value.info.message

    with pytest.raises(BotParamsError) as interval:
        validate_bot_params(REBALANCE, {**RAW, "interval": "2d"})
    assert "interval" in interval.value.info.message


def test_the_rebalance_defaults_are_the_binance_ones() -> None:
    values = validate_bot_params(REBALANCE, {**RAW, "trigger_type": "threshold", "interval": None})
    assert values["quote"] == "USDT"
    assert values["threshold"] == "5"
    assert values["sell_all_on_stop"] is False


async def test_preview_gives_the_initial_orders_at_the_given_prices() -> None:
    # The initial allocation of 1,000 at BTC 20,000, ETH 1,000, BNB 300 (see test_f21_rebalance):
    # BUY 0.025 BTC, BUY 0.3 ETH, BUY 0.633 BNB.
    service = BotService(None, None, None, FakeMarket())  # type: ignore[arg-type]
    result = await service.rebalance_preview(
        RAW,
        {"BTCUSDT": D(20000), "ETHUSDT": D(1000), "BNBUSDT": D(300)},
    )
    assert [(o["symbol"], o["side"], o["quantity"]) for o in result["orders"]] == [
        ("BTCUSDT", "BUY", "0.025"),
        ("ETHUSDT", "BUY", "0.3"),
        ("BNBUSDT", "BUY", "0.633"),
    ]
    assert result["timeframe"] == "1d"
    assert result["every"] == 1


async def test_preview_needs_a_price_for_every_coin() -> None:
    service = BotService(None, None, None, FakeMarket())  # type: ignore[arg-type]
    with pytest.raises(DomainError) as missing:
        await service.rebalance_preview(RAW, {"BTCUSDT": D(20000)})
    assert missing.value.info.code == "invalid_request"


async def test_start_creates_an_agent_session_with_the_deterministic_driver(
    tmp_path: Path,
) -> None:
    rig = build(tmp_path)
    try:
        rig.candles.script(9, "20000", "1000", "300")  # the last closed hourly candle
        service = BotService(None, None, None, FakeMarket(), rig.agents)  # type: ignore[arg-type]
        view = await service.rebalance_start({**RAW, "trigger_type": "threshold"})
        config = view.record.config
        assert config.driver == DRIVER_REBALANCE
        assert config.symbols == ("BTCUSDT", "ETHUSDT", "BNBUSDT")
        assert config.start_value == D(1000)
        assert config.timeframe == "1h"
        assert config.take_profit_pct is None
        numbers = await service.rebalance_numbers(view)
        # Nothing is bought yet: the equity is the budget, and the buy and hold at the start prices
        # is the same budget (10.1 USDT cash + 0.025 BTC + 0.3 ETH + 0.633 BNB at 20,000/1,000/300).
        assert numbers == {
            "equity": "1000",
            "pnl": "0",
            "targets": {"BTC": "50", "ETH": "30", "BNB": "20"},
            "current": {"BTC": "0", "ETH": "0", "BNB": "0"},
            "rebalances": 0,
            "hold_value": "1000",
            "pnl_vs_hold": "0",
        }
    finally:
        await rig.close()


def test_the_rebalance_setup_round_trips_through_the_store_format() -> None:
    from papertrading.bots.rebalance import setup_from_json, setup_from_params, setup_to_json

    setup = setup_from_params(validate_bot_params(REBALANCE, RAW))
    again = setup_from_json(setup_to_json(setup))
    assert again == setup
    assert list(again.targets) == ["BTCUSDT", "ETHUSDT", "BNBUSDT"]
    assert BTCUSDT.symbol == "BTCUSDT"


def test_setup_request_builds_the_three_coin_session_request() -> None:
    request = setup_request()
    assert request.symbols == ["BTCUSDT", "ETHUSDT", "BNBUSDT"]
    assert request.driver == DRIVER_REBALANCE


class FakeTickerFeed:
    """Public last prices for the coins, as the exchange's ticker source serves them."""

    def __init__(self, prices: dict[str, str]) -> None:
        self._prices = {s: Decimal(p) for s, p in prices.items()}
        self.calls = 0

    async def fetch_tickers_for(self, symbols: list[str]) -> list[Ticker]:
        self.calls += 1
        return [
            Ticker(s, self._prices[s], None, None, None, None) for s in symbols if s in self._prices
        ]


async def test_preview_takes_the_current_prices_from_the_market_data_port() -> None:
    # The same orders as the explicit prices of the test above.
    feed = FakeTickerFeed({"BTCUSDT": "20000", "ETHUSDT": "1000", "BNBUSDT": "300"})
    tickers = TickerService(feed, lambda: 1_000_000)  # type: ignore[arg-type]
    service = BotService(None, None, None, FakeMarket(), tickers=tickers)  # type: ignore[arg-type]

    result = await service.rebalance_preview(RAW, None)

    assert feed.calls == 1
    assert [(o["symbol"], o["side"], o["quantity"]) for o in result["orders"]] == [
        ("BTCUSDT", "BUY", "0.025"),
        ("ETHUSDT", "BUY", "0.3"),
        ("BNBUSDT", "BUY", "0.633"),
    ]


async def test_preview_prices_the_caller_gives_win_over_the_port() -> None:
    feed = FakeTickerFeed({"BTCUSDT": "1", "ETHUSDT": "1", "BNBUSDT": "1"})
    tickers = TickerService(feed, lambda: 1_000_000)  # type: ignore[arg-type]
    service = BotService(None, None, None, FakeMarket(), tickers=tickers)  # type: ignore[arg-type]

    result = await service.rebalance_preview(
        RAW, {"BTCUSDT": D(20000), "ETHUSDT": D(1000), "BNBUSDT": D(300)}
    )

    assert feed.calls == 0
    assert result["orders"][0]["quantity"] == "0.025"


async def test_preview_without_prices_or_a_port_still_asks_for_them() -> None:
    service = BotService(None, None, None, FakeMarket())  # type: ignore[arg-type]
    with pytest.raises(DomainError) as missing:
        await service.rebalance_preview(RAW, None)
    assert missing.value.info.code == "invalid_request"


async def test_preview_reports_a_coin_the_port_does_not_know() -> None:
    feed = FakeTickerFeed({"BTCUSDT": "20000", "ETHUSDT": "1000"})
    tickers = TickerService(feed, lambda: 1_000_000)  # type: ignore[arg-type]
    service = BotService(None, None, None, FakeMarket(), tickers=tickers)  # type: ignore[arg-type]
    with pytest.raises(DomainError) as unknown:
        await service.rebalance_preview(RAW, None)
    assert unknown.value.info.location == "prices"
