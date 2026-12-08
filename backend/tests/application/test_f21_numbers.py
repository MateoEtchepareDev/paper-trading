"""F21 bot numbers on hand-made fills: the DCA round numbers (rounds, average entry, DCA count)."""

from decimal import Decimal

import pytest

from papertrading.bots.numbers import dca_numbers
from papertrading.domain.models import Fill, Side


def _fill(
    trade_id: int,
    side: Side,
    price: str,
    qty: str,
    quote: str,
    commission: str,
    asset: str,
) -> Fill:
    return Fill(
        trade_id=trade_id,
        order_id=trade_id,
        symbol="BTCUSDT",
        side=side,
        price=Decimal(price),
        qty=Decimal(qty),
        quote_qty=Decimal(quote),
        commission=Decimal(commission),
        commission_asset=asset,
        is_maker=True,
        time=trade_id,
    )


def test_dca_rounds_average_entry_and_dca_count_by_hand() -> None:
    # Round 1: base buy 1.0 at 100 (cost 100); DCA buy 1.0 at 90 (cost 90); sell 2.0 at 99.75
    # (cost of the round closed: flat). One round completed.
    # Round 2: base buy 1.0 at 80 with a 0.001 BTC fee (net 0.999, cost 80), then DCA buy 2.0 at
    # 70 with a 0.002 BTC fee (net 1.998, cost 140). Open: net 2.997 BTC, cost 220; average
    # 220 / 2.997 = 73.40674; one DCA order filled in the open round.
    fills = [
        _fill(1, Side.BUY, "100", "1.0", "100", "0", "BTC"),
        _fill(2, Side.BUY, "90", "1.0", "90", "0", "BTC"),
        _fill(3, Side.SELL, "99.75", "2.0", "199.5", "0.1995", "USDT"),
        _fill(4, Side.BUY, "80", "1.0", "80", "0.001", "BTC"),
        _fill(5, Side.BUY, "70", "2.0", "140", "0.002", "BTC"),
    ]
    numbers = dca_numbers(
        fills,
        "BTC",
        final_equity=Decimal(1000),
        initial=Decimal(1000),
        dust=Decimal("0.00001"),
    )
    assert numbers.rounds_completed == 1
    assert numbers.dca_filled == 1
    assert numbers.base_held == Decimal("2.997")
    assert float(numbers.average_entry or 0) == pytest.approx(73.40674, abs=1e-5)
