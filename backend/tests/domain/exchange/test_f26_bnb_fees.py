"""F26 BNB fees on real fills. Every number is worked by hand.

Fees are 0.1% taker, with the 25% BNB discount. A BUY 0.1 BTC @50,000 is a notional of 5,000:
the normal fee is 5 USDT, which is 0.1 BTC in the base asset (0.1 x 0.001 = 0.0001 BTC). With BNB
the fee is 5 x 0.75 = 3.75 USDT, which at BNBUSDT 500 is 0.0075 BNB.
"""

from decimal import Decimal

from papertrading.domain.engine.settings import BacktestSettings
from papertrading.domain.engine.step import Engine
from papertrading.domain.exchange.account import Account
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.wallet import Wallet
from papertrading.domain.models import Candle, OrderRequest, OrderType, Side

from ..fixtures import BTCUSDT

D = Decimal
SYMBOLS = {"BTCUSDT": BTCUSDT}
MIN = 60_000
T1 = MIN


def account(balances: dict[str, str], use_bnb: bool = True) -> Account:
    wallet = Wallet({k: D(v) for k, v in balances.items()})
    return Account(wallet, SYMBOLS, FeeSchedule(use_bnb=use_bnb), owner_id="test")


def market(side: Side, qty: str) -> OrderRequest:
    return OrderRequest(symbol="BTCUSDT", side=side, type=OrderType.MARKET, quantity=D(qty))


def test_a_buy_pays_the_fee_in_bnb_at_the_latest_bnbusdt_price() -> None:
    # BNB 1 and BNBUSDT 500: the fee is 3.75 / 500 = 0.0075 BNB, so BNB free is 0.9925. The BTC
    # received is the full 0.1, and the USDT spent is 5,000 of 10,000.
    acct = account({"USDT": "10000", "BTC": "0", "BNB": "1"})
    acct.set_bnb_price(D("500"))
    order = acct.place(market(Side.BUY, "0.1"), D("50000"), 1)
    fill = acct.apply_fill(order.order_id, D("50000"), D("0.1"), False, 2)
    assert (fill.commission, fill.commission_asset) == (D("0.0075"), "BNB")
    assert acct._wallet.balance("BNB").free == D("0.9925")
    assert acct._wallet.balance("BTC").total == D("0.1")
    assert acct._wallet.balance("USDT").total == D("5000")


def test_a_sell_pays_the_fee_in_bnb_too() -> None:
    # Sell 0.1 BTC @50,000: 5,000 USDT in in full, and the same 0.0075 BNB out (BNB free 0.9925).
    acct = account({"USDT": "0", "BTC": "0.1", "BNB": "1"})
    acct.set_bnb_price(D("500"))
    order = acct.place(market(Side.SELL, "0.1"), D("50000"), 1)
    fill = acct.apply_fill(order.order_id, D("50000"), D("0.1"), False, 2)
    assert (fill.commission, fill.commission_asset) == (D("0.0075"), "BNB")
    assert acct._wallet.balance("USDT").total == D("5000")
    assert acct._wallet.balance("BNB").free == D("0.9925")


def test_without_bnb_balance_the_buy_fee_is_paid_in_the_base_asset() -> None:
    # BNB 0 is below the 0.0075 BNB fee, so the fee is 0.1 x 0.001 = 0.0001 BTC. BTC total is
    # 0.1 - 0.0001 = 0.0999.
    acct = account({"USDT": "10000", "BTC": "0", "BNB": "0"})
    acct.set_bnb_price(D("500"))
    order = acct.place(market(Side.BUY, "0.1"), D("50000"), 1)
    fill = acct.apply_fill(order.order_id, D("50000"), D("0.1"), False, 2)
    assert (fill.commission, fill.commission_asset) == (D("0.0001"), "BTC")
    assert acct._wallet.balance("BTC").total == D("0.0999")


def test_without_a_bnb_price_the_fee_is_paid_in_the_received_asset() -> None:
    # BNB 1 but no BNBUSDT price is known: the fee stays 0.0001 BTC, and BNB is untouched at 1.
    acct = account({"USDT": "10000", "BTC": "0", "BNB": "1"})
    order = acct.place(market(Side.BUY, "0.1"), D("50000"), 1)
    fill = acct.apply_fill(order.order_id, D("50000"), D("0.1"), False, 2)
    assert (fill.commission, fill.commission_asset) == (D("0.0001"), "BTC")
    assert acct._wallet.balance("BNB").total == D("1")


def candle(t: int, o: float, h: float, low: float, c: float) -> Candle:
    return Candle(t=t, o=o, h=h, l=low, c=c, v=1000.0)


def engine(closes: dict[int, Decimal] | None) -> Engine:
    settings = BacktestSettings(
        symbol="BTCUSDT",
        initial_balances={"USDT": D("10000"), "BTC": D("0"), "BNB": D("1")},
        fees=FeeSchedule(use_bnb=True),
        slippage_bps=D("0"),
        bnb_closes=closes,
    )
    return Engine(settings, SYMBOLS)


def test_a_backtest_candle_pays_bnb_fees_at_the_bnbusdt_close_of_that_candle() -> None:
    # A market buy 0.1 placed before T1 fills at the open of the candle at T1 (50,000). The BNBUSDT
    # close of that candle is 500, so the fee is 0.0075 BNB: BNB free 0.9925, BTC 0.1.
    run = engine({T1: D("500")})
    run.account.place(market(Side.BUY, "0.1"), D("50000"), 0)
    run.process(candle(T1, 50000, 50000, 50000, 50000))
    assert run.wallet.balance("BNB").free == D("0.9925")
    assert run.wallet.balance("BTC").total == D("0.1")


def test_a_backtest_without_bnbusdt_candles_pays_in_the_received_asset() -> None:
    # No BNBUSDT candles in the run: the same buy pays 0.0001 BTC, so BTC is 0.0999 and BNB stays 1.
    run = engine(None)
    run.account.place(market(Side.BUY, "0.1"), D("50000"), 0)
    run.process(candle(T1, 50000, 50000, 50000, 50000))
    assert run.wallet.balance("BTC").total == D("0.0999")
    assert run.wallet.balance("BNB").total == D("1")
