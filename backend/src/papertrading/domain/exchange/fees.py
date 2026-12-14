from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal

from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.models import Side

_EIGHT_DP = Decimal("0.00000001")
_ONE = Decimal("1")
_ZERO = Decimal("0")
BNB = "BNB"
# The BNB fee discount is priced with BNBUSDT, so it applies to symbols quoted in USDT.
BNB_PRICE_QUOTE = "USDT"


@dataclass(frozen=True, slots=True)
class FeeSchedule:
    maker: Decimal = Decimal("0.001")
    taker: Decimal = Decimal("0.001")
    bnb_discount: Decimal = Decimal("0.25")
    use_bnb: bool = False


# Binance USDⓈ-M futures, regular user (VIP 0): 0.02% maker, 0.05% taker, no BNB discount here.
USDM_FEES = FeeSchedule(maker=Decimal("0.0002"), taker=Decimal("0.0005"))


def commission(
    fill_side: Side,
    price: Decimal,
    qty: Decimal,
    is_maker: bool,
    info: SymbolInfo,
    fees: FeeSchedule,
    bnb_free: Decimal = _ZERO,
    bnb_quote_price: Decimal | None = None,
) -> tuple[Decimal, str]:
    rate = fees.maker if is_maker else fees.taker
    if fees.use_bnb and bnb_quote_price is not None and bnb_quote_price > _ZERO:
        bnb_fee = _round_down(price * qty * rate * (_ONE - fees.bnb_discount) / bnb_quote_price)
        if bnb_free >= bnb_fee:
            return bnb_fee, BNB
    if fill_side is Side.BUY:
        return _round_down(qty * rate), info.base_asset
    return _round_down(price * qty * rate), info.quote_asset


def _round_down(amount: Decimal) -> Decimal:
    return amount.quantize(_EIGHT_DP, rounding=ROUND_DOWN)
