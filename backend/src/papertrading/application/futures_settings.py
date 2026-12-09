"""F25 futures settings per symbol (leverage, margin mode, position mode, trigger price type),
saved in the person's settings. A futures backtest uses them when its call leaves them out."""

import json
from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Protocol

from papertrading.application.fee_settings import PersonSettingStore
from papertrading.application.futures_backtest import check_futures_request
from papertrading.domain.errors import DomainError
from papertrading.domain.exchange.brackets import BracketBook
from papertrading.domain.exchange.futures import check_leverage

KEY_PREFIX = "futures.settings."


@dataclass(frozen=True)
class FuturesDefaults:
    symbol: str
    leverage: int = 1
    margin_mode: str = "ISOLATED"
    position_mode: str = "ONE_WAY"
    trigger_price_type: str = "LAST"

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


class BracketSource(Protocol):
    def __call__(self) -> BracketBook: ...


class FuturesSettingsService:
    def __init__(self, store: PersonSettingStore, brackets: BracketSource) -> None:
        self._store = store
        self._brackets = brackets

    def defaults(self, symbol: str) -> FuturesDefaults:
        raw = self._store.get(KEY_PREFIX + symbol)
        if raw is None:
            return FuturesDefaults(symbol)
        data = json.loads(raw)
        return FuturesDefaults(
            symbol=symbol,
            leverage=int(data["leverage"]),
            margin_mode=str(data["margin_mode"]),
            position_mode=str(data["position_mode"]),
            trigger_price_type=str(data["trigger_price_type"]),
        )

    def save(
        self,
        symbol: str,
        leverage: int,
        margin_mode: str,
        position_mode: str,
        trigger_price_type: str,
    ) -> FuturesDefaults:
        """Check the settings as a futures backtest would, and the leverage against the bracket
        of a flat position (the most leverage the symbol allows at all), then save them."""
        error = check_futures_request(
            "futures", leverage, margin_mode, position_mode, trigger_price_type, False
        )
        if error is not None:
            raise DomainError(error)
        check_leverage(self._brackets().table_for(symbol), leverage, Decimal(0))
        value = FuturesDefaults(symbol, leverage, margin_mode, position_mode, trigger_price_type)
        self._store.set(KEY_PREFIX + symbol, json.dumps(value.as_dict(), sort_keys=True))
        return value

    def resolve(
        self,
        symbol: str,
        market: str,
        leverage: int | None,
        margin_mode: str | None,
        position_mode: str | None,
        trigger_price_type: str | None,
    ) -> FuturesDefaults:
        """The call's futures fields, with the saved settings of the symbol for those left out.
        A spot call gets the plain defaults, so the spot checks see what they expect."""
        base = self.defaults(symbol) if market == "futures" else FuturesDefaults(symbol)
        return FuturesDefaults(
            symbol=symbol,
            leverage=base.leverage if leverage is None else leverage,
            margin_mode=base.margin_mode if margin_mode is None else margin_mode,
            position_mode=base.position_mode if position_mode is None else position_mode,
            trigger_price_type=(
                base.trigger_price_type if trigger_price_type is None else trigger_price_type
            ),
        )


def resolve_futures(
    service: FuturesSettingsService | None,
    symbol: str,
    market: str,
    leverage: int | None,
    margin_mode: str | None,
    position_mode: str | None,
    trigger_price_type: str | None,
) -> FuturesDefaults:
    """resolve() when there is a service; the plain defaults with the call's values otherwise."""
    if service is not None:
        return service.resolve(
            symbol, market, leverage, margin_mode, position_mode, trigger_price_type
        )
    base = FuturesDefaults(symbol)
    return FuturesDefaults(
        symbol,
        base.leverage if leverage is None else leverage,
        base.margin_mode if margin_mode is None else margin_mode,
        base.position_mode if position_mode is None else position_mode,
        base.trigger_price_type if trigger_price_type is None else trigger_price_type,
    )
