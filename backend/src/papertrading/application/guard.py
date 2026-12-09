"""F12 overfitting guard: attempt counting, the frozen holdout cutoff, and the person-only settings.

A disabled guard (no store) behaves as holdout off and keeps no attempts. Attempts and holdout
state are only written through this service.
"""

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime

from papertrading.application.market_data import MarketDataService
from papertrading.application.ports import TIMEFRAME_MS, AttemptKey, GuardStore
from papertrading.application.runs import BacktestRequest, RunRecord, code_hash, invalid_request
from papertrading.domain.errors import DomainError, ErrorInfo
from papertrading.domain.guard.holdout import clip_period, frozen_cutoff
from papertrading.domain.guard.warnings import HoldoutState

HOLDOUT_KEY = "holdout_pct"
EPOCH_KEY = "epoch"
MAX_HOLDOUT_PCT = 100.0
KIND_BACKTEST = "backtest"
KIND_HOLDOUT = "holdout"


def attempt_key(req: BacktestRequest) -> AttemptKey:
    params = json.dumps(dict(req.params), sort_keys=True, default=str)
    values: list[object] = [
        str(req.initial_quote),
        str(req.slippage_bps),
        None if req.max_volume_pct is None else str(req.max_volume_pct),
        req.seed,
    ]
    if req.bar_magnifier:  # F23: only when on, so attempts made before it keep their identity
        values.append("bar_magnifier")
    if req.market != "spot":  # F25: futures settings are part of an attempt's identity
        values.append(
            [req.market, req.leverage, req.margin_mode, req.position_mode, req.trigger_price_type]
        )
    settings = json.dumps(values)
    return AttemptKey(code_hash(req.code), params, settings)


def _day(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%d")


def holdout_hidden(cutoff: int) -> DomainError:
    return DomainError(
        ErrorInfo(
            code="holdout_period",
            message="The period is in the holdout.",
            hint=f"the holdout hides data from {_day(cutoff)} on; use an earlier period",
            location="start",
        )
    )


class GuardService:
    def __init__(
        self,
        store: GuardStore | None,
        market: MarketDataService | None,
        clock: Callable[[], int],
        initial_holdout_pct: float = 0.0,
    ) -> None:
        self._store = store
        self._market = market
        self._clock = clock
        self._initial_pct = initial_holdout_pct

    @property
    def enabled(self) -> bool:
        return self._store is not None

    def holdout_pct(self) -> float:
        if self._store is None:
            return 0.0
        stored = self._store.get_setting(HOLDOUT_KEY)
        if stored is None:
            self._store.set_setting(HOLDOUT_KEY, repr(self._initial_pct))
            return self._initial_pct
        return float(stored)

    def set_holdout_pct(self, pct: float) -> bool:
        """Person only (no MCP tool). Changing the share clears every frozen cutoff."""
        if self._store is None:
            raise invalid_request("holdout_pct", "the overfitting guard is not available")
        if not 0.0 <= pct < MAX_HOLDOUT_PCT:
            raise invalid_request("holdout_pct", "holdout_pct must be from 0 up to 100")
        changed = pct != self.holdout_pct()
        if changed:
            self._store.set_setting(HOLDOUT_KEY, repr(float(pct)))
            self._store.cutoffs_clear()
        return changed

    def now(self) -> int:
        return self._clock()

    def epoch(self) -> int:
        if self._store is None:
            return 1
        stored = self._store.get_setting(EPOCH_KEY)
        return 1 if stored is None else int(stored)

    def reset_attempts(self) -> int:
        """Person only. Starts a new epoch; the old attempts stay in the database."""
        if self._store is None:
            raise invalid_request("attempts", "the overfitting guard is not available")
        new_epoch = self.epoch() + 1
        self._store.set_setting(EPOCH_KEY, str(new_epoch))
        return new_epoch

    def cutoffs(self) -> list[tuple[str, str, int]]:
        return [] if self._store is None else self._store.cutoffs()

    def cutoff_for(self, symbol: str, timeframe: str) -> int | None:
        """The frozen cutoff; it is set from the stored candles the first time it is needed."""
        if self._store is None or self._market is None or self.holdout_pct() == 0.0:
            return None
        frozen = self._store.cutoff_get(symbol, timeframe)
        if frozen is not None:
            return frozen
        stored = self._market.stored_range(symbol, timeframe)
        if stored is None:
            return None
        cutoff = frozen_cutoff(stored[0], stored[1], self.holdout_pct(), TIMEFRAME_MS[timeframe])
        self._store.cutoff_put(symbol, timeframe, cutoff, self._clock())
        return cutoff

    async def guard_request(self, req: BacktestRequest) -> tuple[BacktestRequest, str | None]:
        """Clip a backtest request to the holdout. Returns the request and a note, if clipped.

        The first use downloads the requested range up to now, so the cutoff is frozen from the
        latest stored candle.
        """
        if self._store is None or self._market is None or self.holdout_pct() == 0.0:
            return req, None
        if self._store.cutoff_get(req.symbol, req.timeframe) is None:
            await self._market.download(req.symbol, req.timeframe, req.start, self._clock())
        cutoff = self.cutoff_for(req.symbol, req.timeframe)
        if cutoff is None:
            return req, None
        clipped = clip_period(req.start, req.end, cutoff)
        if clipped is None:
            raise holdout_hidden(cutoff)
        start, end = clipped
        if end == req.end:
            return req, None
        note = f"end clipped to {_day(cutoff)}: the holdout hides data from there on"
        return replace(req, start=start, end=end), note

    def register_attempt(
        self, req: BacktestRequest, run_id: str, sharpe: float | None
    ) -> tuple[int, list[float]] | None:
        """Record the attempt. Returns (attempts overlapping the period, their Sharpes)."""
        if self._store is None:
            return None
        epoch = self.epoch()
        self._store.add_attempt(
            epoch,
            attempt_key(req),
            req.symbol,
            req.timeframe,
            req.start,
            req.end,
            sharpe,
            run_id,
            self._clock(),
        )
        rows = self._store.attempts_overlapping(
            epoch, req.symbol, req.timeframe, req.start, req.end
        )
        sharpes = [row.sharpe for row in rows if row.sharpe is not None]
        return len(rows), sharpes

    def holdout_state(self, record: RunRecord) -> HoldoutState:
        if record.kind == KIND_HOLDOUT:
            return "not_applicable"
        req = record.request
        cutoff = self.cutoff_for(req.symbol, req.timeframe)
        if cutoff is None or self._store is None:
            return "off"
        looks = self._store.looks(req.symbol, req.timeframe, cutoff)
        key = attempt_key(req)
        if any(look.key == key for look in looks):
            return "checked"
        return "unchecked"

    def record_look(
        self, req: BacktestRequest, cutoff: int, source_run_id: str, holdout_run_id: str
    ) -> int:
        """Count one look at the holdout; returns the number of looks at this cutoff."""
        if self._store is None:
            raise invalid_request("holdout", "the overfitting guard is not available")
        self._store.look_add(
            req.symbol,
            req.timeframe,
            cutoff,
            attempt_key(req),
            source_run_id,
            holdout_run_id,
            self._clock(),
        )
        return len(self._store.looks(req.symbol, req.timeframe, cutoff))

    def describe(self) -> str:
        """The one line that get_guide shows."""
        pct = self.holdout_pct()
        if pct == 0.0:
            return "holdout: off"
        frozen = self.cutoffs()
        if not frozen:
            return f"holdout: {pct:g}%, the cutoff is set at first use"
        parts = [f"data from {_day(cut)} on is hidden for {sym} {tf}" for sym, tf, cut in frozen]
        return f"holdout: {pct:g}%, " + "; ".join(parts)
