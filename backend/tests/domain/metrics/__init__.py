from decimal import Decimal

from papertrading.domain.models import Candle, Fill, Side

HOUR_MS = 3_600_000
DAY_MS = 86_400_000


def fill(
    time: int,
    side: Side,
    qty: str,
    price: str,
    commission: str = "0",
    commission_asset: str = "USDT",
    symbol: str = "BTCUSDT",
) -> Fill:
    quantity = Decimal(qty)
    unit = Decimal(price)
    return Fill(
        trade_id=time,
        order_id=time,
        symbol=symbol,
        side=side,
        price=unit,
        qty=quantity,
        quote_qty=quantity * unit,
        commission=Decimal(commission),
        commission_asset=commission_asset,
        is_maker=False,
        time=time,
    )


def candle(time: int, close: float) -> Candle:
    return Candle(t=time, o=close, h=close, l=close, c=close, v=1.0)


def candles_from(times: list[int], closes: list[float]) -> list[Candle]:
    return [candle(time, close) for time, close in zip(times, closes, strict=True)]
