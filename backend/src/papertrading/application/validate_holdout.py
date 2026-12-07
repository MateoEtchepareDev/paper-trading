"""F12 U9: validate_on_holdout. One look at the hidden data with the exact code of a done run."""

from dataclasses import dataclass, replace

from papertrading.application.guard import KIND_BACKTEST, GuardService
from papertrading.application.market_data import MarketDataService
from papertrading.application.ports import TIMEFRAME_MS
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import (
    RunRecord,
    RunRegistry,
    RunStatus,
    invalid_request,
    run_not_found,
)
from papertrading.domain.errors import DomainError, ErrorInfo
from papertrading.domain.guard.warnings import Notice, look_notice


@dataclass(frozen=True)
class HoldoutCheck:
    source: RunRecord
    holdout: RunRecord
    cutoff: int
    looks: int
    warnings: list[str]
    notices: list[Notice]


def _holdout_off() -> DomainError:
    return DomainError(
        ErrorInfo(
            code="holdout_off",
            message="The holdout is off, so there is no unseen data to check on.",
            hint="the person can set a holdout share in the app settings",
            location="holdout_pct",
        )
    )


class ValidateOnHoldout:
    def __init__(
        self,
        market: MarketDataService,
        backtests: RunBacktest,
        registry: RunRegistry,
        guard: GuardService,
    ) -> None:
        self._market = market
        self._backtests = backtests
        self._registry = registry
        self._guard = guard

    async def execute(self, run_id: str) -> HoldoutCheck:
        source = await self._registry.find(run_id)
        if source is None:
            raise run_not_found(run_id)
        if source.kind != KIND_BACKTEST:
            raise invalid_request("run_id", "give the id of a backtest run, not of a holdout look")
        if source.status is not RunStatus.DONE:
            raise invalid_request(
                "run_id", f"the run is {source.status}; only a done run can be checked"
            )
        if self._guard.holdout_pct() == 0.0:
            raise _holdout_off()
        req = source.request
        await self._market.download(req.symbol, req.timeframe, req.start, self._guard.now())
        cutoff = self._guard.cutoff_for(req.symbol, req.timeframe)
        if cutoff is None:
            raise DomainError(
                ErrorInfo(
                    code="no_data",
                    message="No candles are stored for this market.",
                    hint=f"call download_data for {req.symbol} {req.timeframe} first",
                )
            )
        if req.end > cutoff:
            raise DomainError(
                ErrorInfo(
                    code="holdout_period",
                    message="The run's period reaches into the holdout.",
                    hint="run it again with an end before the cutoff, then check it",
                    location="end",
                )
            )
        latest = self._latest_open(req.symbol, req.timeframe)
        if latest is None or latest < cutoff:
            raise DomainError(
                ErrorInfo(
                    code="no_data",
                    message="No candles are stored after the holdout cutoff yet.",
                    hint=f"call download_data for {req.symbol} {req.timeframe}, then try again",
                )
            )
        step = TIMEFRAME_MS[req.timeframe]
        look_request = replace(req, start=cutoff, end=latest + step)
        holdout = await self._backtests.start_holdout(look_request, run_id)
        holdout = await self._backtests.run(holdout)
        if holdout.error is not None:
            raise DomainError(holdout.error)
        looks = self._guard.record_look(req, cutoff, run_id, holdout.run_id)
        notices = [n for n in [look_notice(looks)] if n is not None]
        notices.extend(holdout.notices)
        warnings = [notice.message for notice in notices]
        return HoldoutCheck(source, holdout, cutoff, looks, warnings, notices)

    def _latest_open(self, symbol: str, timeframe: str) -> int | None:
        stored = self._market.stored_range(symbol, timeframe)
        return None if stored is None else stored[1]
