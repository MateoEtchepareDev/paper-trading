"""F28 phase A margin backtests: the request checks and the account terms. Hand numbers: the
default 3x isolated tier has the margin call at 1.2 and the liquidation at 1.18; a candle of one
minute is under the 1h limit, a 1h candle is not."""

from decimal import Decimal

from papertrading.application.margin_backtest import (
    check_margin_quote,
    check_margin_request,
    margin_terms,
)
from papertrading.domain.exchange.margin_rules import default_margin_rules

MINUTE_MS = 60_000
HOUR_MS = 3_600_000


def test_a_margin_request_takes_isolated_or_cross_with_one_way_and_last() -> None:
    assert check_margin_request("ISOLATED", "ONE_WAY", "LAST", False, MINUTE_MS) is None
    assert check_margin_request("CROSS", "ONE_WAY", "LAST", False, MINUTE_MS) is None
    error = check_margin_request("SPLIT", "ONE_WAY", "LAST", False, MINUTE_MS)
    assert error is not None and error.location == "margin_mode"


def test_a_margin_request_refuses_hedge_mark_and_the_bar_magnifier() -> None:
    hedge = check_margin_request("ISOLATED", "HEDGE", "LAST", False, MINUTE_MS)
    mark = check_margin_request("ISOLATED", "ONE_WAY", "MARK", False, MINUTE_MS)
    magnifier = check_margin_request("ISOLATED", "ONE_WAY", "LAST", True, MINUTE_MS)
    assert hedge is not None and mark is not None and magnifier is not None
    assert magnifier.location == "bar_magnifier"


def test_hourly_candles_are_refused_for_margin_backtests() -> None:
    # Interest is charged per candle hour, so a 1h candle (exactly one hour) is refused.
    assert check_margin_request("ISOLATED", "ONE_WAY", "LAST", False, HOUR_MS - MINUTE_MS) is None
    error = check_margin_request("ISOLATED", "ONE_WAY", "LAST", False, HOUR_MS)
    assert error is not None and error.location == "timeframe"


def test_margin_backtests_need_a_usdt_quote() -> None:
    assert check_margin_quote("USDT") is None
    error = check_margin_quote("BUSD")
    assert error is not None and error.location == "symbol"


def test_the_terms_come_from_the_default_rules() -> None:
    # Isolated 3x: margin call 1.2, liquidation 1.18; hourly 0.0001; liquidation fee 0.02.
    terms = margin_terms(default_margin_rules(), "ISOLATED", 3, "BTCUSDT")
    assert terms.margin_call == Decimal("1.2")
    assert terms.liquidation == Decimal("1.18")
    assert terms.hourly_rate == Decimal("0.0001")
    assert terms.liquidation_fee == Decimal("0.02")
    assert terms.assets == ("BTC", "USDT")
