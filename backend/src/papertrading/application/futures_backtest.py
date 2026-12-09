"""F25 futures backtests: request checks, the mark and funding data of a run, and the futures
part of its record (brackets version, final positions, liquidations)."""

import hashlib
from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Any

from papertrading.application.market_data import MarketDataService
from papertrading.application.ports import TIMEFRAME_MS
from papertrading.application.runs import RunRecord
from papertrading.domain.engine.settings import FundingPoint, FuturesRun
from papertrading.domain.engine.step import Engine
from papertrading.domain.errors import ErrorInfo
from papertrading.domain.exchange.brackets import BracketBook, bracket_digest
from papertrading.domain.exchange.futures import MarginMode, PositionMode
from papertrading.domain.models import Candle

MARKETS = ("spot", "futures")
TRIGGERS = ("LAST", "MARK")
MAX_LEVERAGE = 125
FIELD_HINT = "the field must be valid for the market; futures fields need market futures"


def _bad(name: str, hint: str) -> ErrorInfo:
    return ErrorInfo(code="invalid_request", message=f"Invalid '{name}'.", hint=hint, location=name)


def check_futures_request(
    market: str,
    leverage: int,
    margin_mode: str,
    position_mode: str,
    trigger_price_type: str,
    bar_magnifier: bool,
) -> ErrorInfo | None:
    """The first field error of the futures settings, or None."""
    if market not in MARKETS:
        return _bad("market", "market must be spot or futures")
    at_defaults = (leverage, margin_mode, position_mode, trigger_price_type) == (
        1,
        "ISOLATED",
        "ONE_WAY",
        "LAST",
    )
    if market == "spot":
        return None if at_defaults else _bad("market", FIELD_HINT)
    if not 1 <= leverage <= MAX_LEVERAGE:
        return _bad("leverage", f"leverage must be a whole number from 1 to {MAX_LEVERAGE}")
    if margin_mode not in {m.value for m in MarginMode}:
        return _bad("margin_mode", "margin_mode must be ISOLATED or CROSS")
    if position_mode not in {m.value for m in PositionMode}:
        return _bad("position_mode", "position_mode must be ONE_WAY or HEDGE")
    if trigger_price_type not in TRIGGERS:
        return _bad("trigger_price_type", "trigger_price_type must be LAST or MARK")
    if bar_magnifier:
        return _bad("bar_magnifier", "the bar magnifier is not available for futures yet")
    return None


def _sha(parts: list[str]) -> str:
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class FuturesInputs:
    """What a futures run loads beyond the trade candles."""

    run: FuturesRun
    fingerprint: str
    mark_gaps: int
    digest: str


async def load_inputs(
    market: MarketDataService,
    brackets: BracketBook,
    symbol: str,
    timeframe: str,
    start: int,
    end: int,
    warm_start: int,
    trade_fingerprint: str,
    leverage: int,
    margin_mode: str,
    position_mode: str,
    trigger_price_type: str,
) -> FuturesInputs:
    """Download and load the mark candles and the funding points of the period, then bundle
    them with the modes and the brackets. The fingerprint covers all of it."""
    step = TIMEFRAME_MS[timeframe]
    await market.download_mark(symbol, timeframe, warm_start, end)
    mark_loaded = market.load_mark(symbol, timeframe, warm_start, end)
    await market.download_funding(symbol, warm_start, end)
    points, funding_fp = market.load_funding(symbol, start, end)
    digest = bracket_digest(brackets)
    run = FuturesRun(
        leverage=leverage,
        margin_mode=MarginMode(margin_mode),
        position_mode=PositionMode(position_mode),
        trigger_price_type=trigger_price_type,
        brackets=brackets,
        marks={c.t: c for c in mark_loaded.candles},
        funding=_sorted(points),
        step_ms=step,
    )
    fingerprint = _sha(
        [trade_fingerprint, mark_loaded.fingerprint, funding_fp, f"brackets:{digest}"]
    )
    return FuturesInputs(run, fingerprint, len(mark_loaded.gaps), digest)


def _sorted(points: list[FundingPoint]) -> list[FundingPoint]:
    return sorted(points, key=lambda point: point.time)


def outcome(engine: Engine, symbol: str, last: Candle | None, digest: str) -> dict[str, Any]:
    """The futures part of a run record, JSON-ready."""
    account = engine.futures_account
    if account is None:
        return {}
    mark = Decimal(str(last.c)) if last is not None else Decimal(0)
    positions = [asdict(view) for view in account.views(symbol, mark)] if mark > 0 else []
    return {
        "bracket_digest": digest,
        "positions": positions,
        "liquidations": [asdict(event) for event in account.liquidations],
        "bad_debt": str(account.bad_debt),
    }


def run_futures_report(record: RunRecord) -> dict[str, Any]:
    """The futures settings a run used, with what it ended with (spot runs read as spot)."""
    req = record.request
    details = record.futures or {}
    metrics = record.metrics
    return {
        "run_id": record.run_id,
        "market": req.market,
        "leverage": req.leverage,
        "margin_mode": req.margin_mode,
        "position_mode": req.position_mode,
        "trigger_price_type": req.trigger_price_type,
        "bracket_digest": details.get("bracket_digest"),
        "positions": details.get("positions", []),
        "liquidations": details.get("liquidations", []),
        "funding_paid": None if metrics is None else metrics.funding_paid,
        "funding_received": None if metrics is None else metrics.funding_received,
        "max_leverage_used": None if metrics is None else metrics.max_leverage_used,
    }
