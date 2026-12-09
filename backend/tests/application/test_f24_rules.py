"""F24 AC3 (rules part): stock lot size, tick, minimum notional, fee presets, sessions and
annualisation by asset class. All values are hand-worked in the comments."""

from decimal import Decimal

import pytest

from application.f24_support import ms
from papertrading.domain.errors import DomainError, ErrorCode
from papertrading.domain.exchange.fees import FeeSchedule, commission
from papertrading.domain.exchange.rules import validate_order
from papertrading.domain.market.calendar import (
    day_of,
    days_per_year,
    is_session_time,
    periods_per_year,
    session_gaps,
    session_times_in,
)
from papertrading.domain.market.stocks import (
    LIVE_HINT,
    refuse_live,
    seed_symbols,
    stock_fee,
    stock_symbol,
    valid_ticker,
)
from papertrading.domain.models import OrderRequest, OrderType, Side, TimeInForce

HOUR = 3_600_000
SPY = seed_symbols()["SPY"]


def buy(
    quantity: str | None = None,
    price: str | None = None,
    order: OrderType = OrderType.MARKET,
    stop: str | None = None,
) -> OrderRequest:
    limit = order in (OrderType.LIMIT, OrderType.LIMIT_MAKER)
    return OrderRequest(
        symbol="SPY",
        side=Side.BUY,
        type=order,
        quantity=None if quantity is None else Decimal(quantity),
        price=None if price is None else Decimal(price),
        stop_price=None if stop is None else Decimal(stop),
        time_in_force=TimeInForce.GTC if limit else None,
    )


def test_ac3_lot_size_is_one_whole_share() -> None:
    # 0.5 shares is below the lot size of 1 and must be refused with a lot-size filter error.
    with pytest.raises(DomainError) as raised:
        validate_order(buy("0.5"), SPY, Decimal("100"))
    assert raised.value.info.code == ErrorCode.FILTER_LOT_SIZE
    validate_order(buy("2"), SPY, Decimal("100"))  # 2 whole shares pass: 200 USD >= 1 USD


def test_ac3_tick_size_is_one_cent() -> None:
    # 100.005 is not a multiple of 0.01 above the 0.01 minimum: (100.005 - 0.01) % 0.01 = 0.005.
    with pytest.raises(DomainError) as raised:
        validate_order(buy("1", "100.005", OrderType.LIMIT), SPY, Decimal("100"))
    assert raised.value.info.code == ErrorCode.FILTER_PRICE
    validate_order(buy("1", "100.01", OrderType.LIMIT), SPY, Decimal("100"))


def test_ac3_minimum_notional_is_one_usd() -> None:
    # One share at 0.50 USD is 0.50 USD, below the 1 USD minimum.
    with pytest.raises(DomainError) as raised:
        validate_order(buy("1", "0.50", OrderType.LIMIT), SPY, Decimal("0.5"))
    assert raised.value.info.code == ErrorCode.FILTER_MIN_NOTIONAL


def test_ac3_stop_orders_are_not_listed_for_stocks() -> None:
    # Only MARKET and LIMIT exist for stocks here, so a STOP_LOSS is refused as a type.
    with pytest.raises(DomainError) as raised:
        validate_order(buy("1", None, OrderType.STOP_LOSS, "90"), SPY, Decimal("100"))
    assert raised.value.info.code == ErrorCode.ORDER_TYPE_NOT_ALLOWED


def test_ac3_fee_presets_zero_and_bps() -> None:
    # stock_zero: 0 on both sides. stock_bps 10: 10 / 10000 = 0.001 per side.
    assert stock_fee("stock_zero") == FeeSchedule(maker=Decimal("0"), taker=Decimal("0"))
    assert stock_fee("stock_bps", Decimal("10")).taker == Decimal("0.001")


def test_ac3_bps_fee_on_a_buy_is_taken_in_shares() -> None:
    # Buy 10 SPY, taker 0.001: fee = 10 * 0.001 = 0.01 shares, so 9.99 shares are kept.
    fee = stock_fee("stock_bps", Decimal("10"))
    amount, asset = commission(Side.BUY, Decimal("100"), Decimal("10"), False, SPY, fee)
    assert (amount, asset) == (Decimal("0.01"), "SPY")


def test_ac3_quote_currency_is_usd_and_stock_symbols_are_not_crypto() -> None:
    assert SPY.quote_asset == "USD"
    assert (SPY.venue, SPY.asset_class) == ("yahoo", "etf")
    assert seed_symbols()["AAPL"].asset_class == "stock"
    assert seed_symbols()["^GSPC"].status == "INDEX"


def test_ac3_index_is_read_only() -> None:
    # Index symbols are not trading, so an order on them is refused as not trading.
    index = seed_symbols()["^GSPC"]
    with pytest.raises(DomainError) as raised:
        validate_order(
            OrderRequest(
                symbol="^GSPC", side=Side.BUY, type=OrderType.MARKET, quantity=Decimal("1")
            ),
            index,
            Decimal("5000"),
        )
    assert raised.value.info.code == "symbol_not_trading"


@pytest.mark.parametrize("ticker", ["SPY", "AAPL", "BRK-B", "^GSPC", "BRK.B"])
def test_valid_yahoo_tickers(ticker: str) -> None:
    assert valid_ticker(ticker)


@pytest.mark.parametrize("ticker", ["", "spy", "BTC/USD", "^", "TOOLONGTICKER1"])
def test_invalid_yahoo_tickers(ticker: str) -> None:
    assert not valid_ticker(ticker)


def test_ac4_live_is_refused_for_yahoo_symbols_only() -> None:
    with pytest.raises(DomainError) as raised:
        refuse_live(SPY)
    assert raised.value.info.code == "live_unavailable"
    assert raised.value.info.hint == LIVE_HINT
    from domain.fixtures import BTCUSDT

    refuse_live(BTCUSDT)
    refuse_live(None)


def test_ac3_annualisation_is_252_days_for_stocks_and_365_for_crypto() -> None:
    assert days_per_year("etf") == 252
    assert days_per_year("stock") == 252
    assert days_per_year("index") == 252
    assert days_per_year("crypto") == 365
    # Daily: 252 trading days; hourly stock: 252 * 7 session bars; crypto hourly: 365 * 24.
    assert periods_per_year("stock", "1d", 86_400_000) == 252
    assert periods_per_year("stock", "1h", HOUR) == 252 * 7
    assert periods_per_year("stock", "5m", 300_000) == 252 * 78
    assert periods_per_year("crypto", "1h", HOUR) == 365 * 24


def test_session_hours_and_days() -> None:
    # Session candles are 09:30 to 15:30 New York for hourly bars (7 a day), none on weekends.
    assert is_session_time(ms(2026, 11, 2, 14, 30), "1h")  # 09:30 EST
    assert not is_session_time(ms(2026, 11, 2, 14, 0), "1h")
    weekend = list(session_times_in(ms(2026, 11, 7), ms(2026, 11, 9), "1h"))
    assert weekend == []
    assert day_of(ms(2026, 11, 2, 14, 30)).isoformat() == "2026-11-02"


def test_ac1_session_gaps_skip_nights_weekends_and_holidays() -> None:
    # Two trading days with every hour except 12:30 NY on the first. Nothing else is a gap.
    day1 = [t for t in session_times_in(ms(2026, 11, 2), ms(2026, 11, 3), "1h")]
    day2 = [t for t in session_times_in(ms(2026, 11, 5), ms(2026, 11, 6), "1h")]
    present = [t for t in day1 if t != ms(2026, 11, 2, 17, 30)] + day2
    gaps = session_gaps(present, "1h", ms(2026, 11, 2), ms(2026, 11, 8), HOUR)
    # 12:30 EST is 17:30 UTC on 2026-11-02; the gap runs to the next session bar.
    assert gaps == [(ms(2026, 11, 2, 17, 30), ms(2026, 11, 2, 18, 30))]


def test_ac3_stock_fee_default_is_zero_and_symbols_are_registry_rows() -> None:
    info = stock_symbol("MSFT", "stock")
    assert info.symbol == "MSFT"
    assert info.venue == "yahoo"
    assert info.lot_size.step_size == Decimal("1")
    assert info.price_filter.tick_size == Decimal("0.01")
    assert info.notional is not None and info.notional.min_notional == Decimal("1")
