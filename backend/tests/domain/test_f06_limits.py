"""F06 engine: the open-order and algo-order limits hold on backtests, with Binance's -2010."""

from papertrading.domain.errors import BINANCE_MAX_ORDERS, ErrorCode
from papertrading.domain.models import OrderStatus, OrderType

from .test_f06_tester import buy, cd, run, script, sell_market_like

CANDLE = [cd(0, 60000, 60100, 59000, 60000)]


def test_the_201st_open_limit_order_is_rejected_with_binance_2010() -> None:
    intents = [buy("0.001", "10000") for _ in range(201)]
    result = run(CANDLE, script({0: intents}))
    assert sum(1 for o in result.orders if o.status is OrderStatus.NEW) == 200
    (rejected,) = result.rejected
    assert rejected.code is ErrorCode.FILTER_MAX_NUM_ORDERS
    assert rejected.binance_code == BINANCE_MAX_ORDERS == -2010
    assert rejected.message == "Filter failure: MAX_NUM_ORDERS"


def test_the_6th_stop_on_one_symbol_is_rejected_with_binance_2010() -> None:
    intents = [sell_market_like("STOP_LOSS", "0.01", "50000") for _ in range(6)]
    result = run(CANDLE, script({0: intents}), btc="1")
    stops = [o for o in result.orders if o.type is OrderType.STOP_LOSS]
    assert len(stops) == 5
    (rejected,) = result.rejected
    assert rejected.code is ErrorCode.FILTER_MAX_NUM_ALGO_ORDERS
    assert rejected.binance_code == -2010
    assert rejected.message == "Filter failure: MAX_NUM_ALGO_ORDERS"
