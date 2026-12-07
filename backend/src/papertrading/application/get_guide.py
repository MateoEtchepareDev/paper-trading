"""U1: the strategy guide, the timeframes, the stored symbols, the holdout and the examples."""

from collections.abc import Mapping
from dataclasses import dataclass, field

from papertrading.application.guard import GuardService
from papertrading.application.market_data import MarketDataService
from papertrading.application.ports import TIMEFRAME_MS


@dataclass(frozen=True)
class GuideResult:
    guide: str
    timeframes: list[str]
    symbols: list[str]
    holdout: str = "holdout: off"
    examples: Mapping[str, str] = field(default_factory=dict[str, str])


class GetGuide:
    def __init__(
        self,
        guide_text: str,
        examples: Mapping[str, str],
        market: MarketDataService,
        guard: GuardService | None = None,
    ) -> None:
        self._guide = guide_text
        self._examples = dict(examples)
        self._market = market
        self._guard = guard

    def execute(self) -> GuideResult:
        stored = sorted({dataset.symbol for dataset in self._market.list()})
        holdout = "holdout: off" if self._guard is None else self._guard.describe()
        return GuideResult(
            guide=self._guide,
            timeframes=list(TIMEFRAME_MS),
            symbols=stored,
            holdout=holdout,
            examples=dict(self._examples),
        )
