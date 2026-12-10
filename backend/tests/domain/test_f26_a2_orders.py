"""F26 A2 order rules without a matcher: spot has no GTD, a futures trailing stop's activation must
not be crossed (-2021), and callbackRate maps to the trailing delta in basis points.

Hand numbers: a SELL trailing stop with activation 100 at a latest price of 100 is crossed (it
would trigger at once); at 101 it is not. A BUY needs its activation below the latest price, so a
BUY at activation 99 with latest 100 is fine and at 100 it is not. callbackRate 0.1 is 10 bps and
20 is 2,000 bps; 0.05 and 20.01 are refused.
"""

from decimal import Decimal

import pytest

from papertrading.application.futures_requests import build_request
from papertrading.domain.errors import DomainError
from papertrading.domain.exchange.account import Account
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.futures import check_activation
from papertrading.domain.exchange.wallet import Wallet
from papertrading.domain.models import OrderRequest, OrderType, Side, TimeInForce

from .fixtures import BTCUSDT

D = Decimal
SYMBOLS = {"BTCUSDT": BTCUSDT}


def test_spot_refuses_good_till_date_as_binance_spot_does() -> None:
    account = Account(Wallet({"USDT": D("1000")}), SYMBOLS, FeeSchedule())
    gtd = OrderRequest(
        symbol="BTCUSDT",
        side=Side.BUY,
        type=OrderType.LIMIT,
        quantity=D("0.1"),
        price=D("90"),
        time_in_force=TimeInForce.GTD,
        good_till_date=3_660_000,
    )
    with pytest.raises(DomainError) as exc:
        account.place(gtd, D("100"), 60_000)
    assert exc.value.info.location == "timeInForce"
    assert "GTC, IOC or FOK" in (exc.value.info.hint or "")
    assert account.open_orders() == []


@pytest.mark.parametrize(
    ("side", "activation", "latest", "refused"),
    [
        (Side.SELL, "100", "100", True),
        (Side.SELL, "101", "100", False),
        (Side.BUY, "100", "100", True),
        (Side.BUY, "99", "100", False),
    ],
)
def test_trailing_activation_crossed_is_refused_with_2021(
    side: Side, activation: str, latest: str, refused: bool
) -> None:
    if not refused:
        check_activation(side, D(activation), D(latest))
        return
    with pytest.raises(DomainError) as exc:
        check_activation(side, D(activation), D(latest))
    assert exc.value.info.binance_code == -2021
    assert exc.value.info.message == "Order would immediately trigger."
    assert exc.value.info.code == "order_would_trigger"


def test_callback_rate_maps_to_basis_points_between_0_1_and_20() -> None:
    low = build_request(
        "BTCUSDT",
        "SELL",
        "TRAILING_STOP_MARKET",
        D("1"),
        None,
        None,
        None,
        False,
        "BOTH",
        callback_rate=D("0.1"),
    )
    high = build_request(
        "BTCUSDT",
        "SELL",
        "TRAILING_STOP_MARKET",
        D("1"),
        None,
        D("99"),
        None,
        False,
        "BOTH",
        callback_rate=D("20"),
    )
    assert (low.type, low.trailing_delta) == (OrderType.STOP_MARKET, 10)
    assert (high.trailing_delta, high.stop_price) == (2000, D("99"))
    for bad in ("0.05", "20.01", "0.105"):
        with pytest.raises(DomainError) as exc:
            build_request(
                "BTCUSDT",
                "SELL",
                "TRAILING_STOP_MARKET",
                D("1"),
                None,
                None,
                None,
                False,
                "BOTH",
                callback_rate=D(bad),
            )
        assert exc.value.info.location == "callbackRate"
