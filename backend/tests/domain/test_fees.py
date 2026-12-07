from decimal import Decimal

import pytest

from papertrading.domain.exchange.fees import BNB, FeeSchedule, commission
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.models import Side

from .fixtures import BNBUSDT, BTCUSDT, ETHBTC

PLAIN = FeeSchedule()
BNB_ON = FeeSchedule(use_bnb=True)
BNB_PRICE = Decimal("600")


@pytest.mark.parametrize(
    ("side", "price", "qty", "is_maker", "info", "fees", "expected"),
    [
        pytest.param(
            Side.BUY,
            "64000",
            "0.5",
            False,
            BTCUSDT,
            PLAIN,
            ("0.0005", "BTC"),
            id="btc-buy-taker-base",
        ),
        pytest.param(
            Side.BUY,
            "64000",
            "0.5",
            True,
            BTCUSDT,
            FeeSchedule(maker=Decimal("0.0008")),
            ("0.0004", "BTC"),
            id="btc-buy-maker-base",
        ),
        pytest.param(
            Side.SELL,
            "64000",
            "0.5",
            False,
            BTCUSDT,
            PLAIN,
            ("32", "USDT"),
            id="btc-sell-taker-quote",
        ),
        pytest.param(
            Side.SELL,
            "64000",
            "0.5",
            True,
            BTCUSDT,
            FeeSchedule(maker=Decimal("0.0008")),
            ("25.6", "USDT"),
            id="btc-sell-maker-quote",
        ),
        pytest.param(
            Side.BUY, "0.02", "2", False, ETHBTC, PLAIN, ("0.002", "ETH"), id="ethbtc-buy-base"
        ),
        pytest.param(
            Side.SELL, "0.02", "1", False, ETHBTC, PLAIN, ("0.00002", "BTC"), id="ethbtc-sell-quote"
        ),
        pytest.param(
            Side.BUY, "600", "1", False, BNBUSDT, PLAIN, ("0.001", "BNB"), id="bnb-buy-base-asset"
        ),
        pytest.param(
            Side.BUY,
            "64000",
            "0.00015",
            False,
            BTCUSDT,
            FeeSchedule(taker=Decimal("0.00075")),
            ("0.00000011", "BTC"),
            id="rounds-down-to-8-dp",
        ),
    ],
)
def test_ac4_commission_without_bnb(
    side: Side,
    price: str,
    qty: str,
    is_maker: bool,
    info: SymbolInfo,
    fees: FeeSchedule,
    expected: tuple[str, str],
) -> None:
    amount, asset = commission(side, Decimal(price), Decimal(qty), is_maker, info, fees)
    assert (amount, asset) == (Decimal(expected[0]), expected[1])


@pytest.mark.parametrize(
    ("side", "is_maker"),
    [(Side.BUY, False), (Side.SELL, False), (Side.BUY, True), (Side.SELL, True)],
    ids=["buy-taker", "sell-taker", "buy-maker", "sell-maker"],
)
def test_ac4_bnb_pays_quarter_less_in_bnb(side: Side, is_maker: bool) -> None:
    # 64000 * 0.5 * 0.001 * 0.75 = 24 USDT, at 600 USDT per BNB = 0.04 BNB
    amount, asset = commission(
        side,
        Decimal("64000"),
        Decimal("0.5"),
        is_maker,
        BTCUSDT,
        BNB_ON,
        bnb_free=Decimal("10"),
        bnb_quote_price=BNB_PRICE,
    )
    assert (amount, asset) == (Decimal("0.04"), BNB)


def test_ac4_bnb_fee_rounds_down_to_eight_decimals() -> None:
    # 64123.45 * 0.00123 * 0.001 * 0.75 / 600 = 0.0000985898... BNB, rounded down
    amount, asset = commission(
        Side.BUY,
        Decimal("64123.45"),
        Decimal("0.00123"),
        False,
        BTCUSDT,
        BNB_ON,
        bnb_free=Decimal("1"),
        bnb_quote_price=BNB_PRICE,
    )
    assert asset == BNB
    assert amount == Decimal("0.00009858")


@pytest.mark.parametrize(
    ("side", "expected"),
    [(Side.BUY, ("0.0005", "BTC")), (Side.SELL, ("32", "USDT"))],
    ids=["buy-falls-back-to-base", "sell-falls-back-to-quote"],
)
def test_ac4_bnb_short_falls_back_to_normal_asset(side: Side, expected: tuple[str, str]) -> None:
    amount, asset = commission(
        side,
        Decimal("64000"),
        Decimal("0.5"),
        False,
        BTCUSDT,
        BNB_ON,
        bnb_free=Decimal("0.01"),
        bnb_quote_price=BNB_PRICE,
    )
    assert (amount, asset) == (Decimal(expected[0]), expected[1])


def test_ac4_bnb_without_price_falls_back() -> None:
    amount, asset = commission(
        Side.BUY,
        Decimal("64000"),
        Decimal("0.5"),
        False,
        BTCUSDT,
        BNB_ON,
        bnb_free=Decimal("10"),
        bnb_quote_price=None,
    )
    assert (amount, asset) == (Decimal("0.0005"), "BTC")


def test_ac4_use_bnb_off_ignores_bnb_balance() -> None:
    amount, asset = commission(
        Side.SELL,
        Decimal("64000"),
        Decimal("0.5"),
        False,
        BTCUSDT,
        PLAIN,
        bnb_free=Decimal("1000"),
        bnb_quote_price=BNB_PRICE,
    )
    assert (amount, asset) == (Decimal("32"), "USDT")
