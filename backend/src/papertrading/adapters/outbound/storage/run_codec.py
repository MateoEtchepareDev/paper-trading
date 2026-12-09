"""Run records <-> storage forms: summary columns (searchable) and the zlib-compressed details blob.

Decimals are stored as strings, floats stay floats (JSON keeps their exact repr).
"""

import json
import zlib
from collections.abc import Mapping
from dataclasses import asdict
from decimal import Decimal
from typing import Any

from papertrading.application.ports import RunRow
from papertrading.application.runs import (
    BacktestRequest,
    RunRecord,
    RunStatus,
    code_hash,
)
from papertrading.domain.engine.step import EquityPoint
from papertrading.domain.errors import ErrorInfo
from papertrading.domain.guard.warnings import Notice
from papertrading.domain.metrics.report import Metrics
from papertrading.domain.metrics.returns import MonthReturn, YearReturn
from papertrading.domain.metrics.round_trips import RoundTrip
from papertrading.domain.metrics.trades import TradeStats
from papertrading.domain.models import (
    Fill,
    Order,
    OrderSource,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
)

SORT_COLUMNS = {
    "created": "created",
    "total_return": "total_return_pct",
    "sharpe": "sharpe",
    "sortino": "sortino",
    "calmar": "calmar",
    "max_drawdown": "max_drawdown_pct",
    "profit_factor": "profit_factor",
    "win_rate": "win_rate_pct",
    "round_trips": "round_trips",
    "deflated_sharpe": "deflated_sharpe",
}


def _dec(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _ndec(value: str | None) -> Decimal | None:
    return None if value is None else Decimal(value)


def dumps(value: object) -> str:
    return json.dumps(value, sort_keys=True, default=str)


def error_json(info: ErrorInfo | None) -> str | None:
    return None if info is None else dumps(asdict(info))


def _error_from(data: Mapping[str, Any]) -> ErrorInfo:
    return ErrorInfo(
        code=data["code"],
        message=data["message"],
        hint=data["hint"],
        location=data["location"],
        binance_code=data["binance_code"],
        details=dict(data["details"]),
    )


def run_columns(record: RunRecord) -> dict[str, Any]:
    """The summary columns of the runs table, as plain values."""
    req = record.request
    m = record.metrics
    trades = m.trades_all if m is not None else None
    drawdown = None if m is None or m.max_drawdown_pct is None else -abs(m.max_drawdown_pct)
    return {
        "run_id": record.run_id,
        "created": record.timings.get("queued", 0),
        "status": str(record.status),
        "strategy": req.strategy,
        "strategy_version": req.strategy_version,
        "code_hash": code_hash(req.code),
        "symbol": req.symbol,
        "timeframe": req.timeframe,
        "period_start": req.start,
        "period_end": req.end,
        "params": dumps(dict(req.params)),
        "initial_quote": str(req.initial_quote),
        "slippage_bps": str(req.slippage_bps),
        "max_volume_pct": _dec(req.max_volume_pct),
        "bar_magnifier": int(req.bar_magnifier),
        "seed": req.seed,
        "name": req.name,
        "quote_asset": record.quote_asset,
        "bars": record.bars,
        "fingerprint": record.fingerprint,
        "gaps": dumps(record.gaps),
        "warnings": dumps(record.warnings),
        "error": error_json(record.error),
        "timings": dumps(record.timings),
        "total_return_pct": None if m is None else m.total_return_pct,
        "buy_and_hold_return_pct": None if m is None else m.buy_and_hold_return_pct,
        "max_drawdown_pct": drawdown,
        "sharpe": None if m is None else m.sharpe,
        "sortino": None if m is None else m.sortino,
        "calmar": None if m is None else m.calmar,
        "round_trips": None if trades is None else trades.trades,
        "win_rate_pct": None if trades is None else trades.win_rate_pct,
        "profit_factor": None if trades is None else trades.profit_factor,
        "warnings_count": len(record.warnings),
        "kind": record.kind,
        "source_run_id": record.source_run_id,
        "deflated_sharpe": None if m is None else m.deflated_sharpe,
        "attempts": None if m is None else m.attempts,
        "sweep_id": record.sweep_id,
    }


def row_of(columns: Mapping[str, Any]) -> RunRow:
    return RunRow(
        run_id=columns["run_id"],
        created=columns["created"],
        status=columns["status"],
        strategy=columns["strategy"],
        strategy_version=columns["strategy_version"],
        symbol=columns["symbol"],
        timeframe=columns["timeframe"],
        start=columns["period_start"],
        end=columns["period_end"],
        params=json.loads(columns["params"]),
        total_return_pct=columns["total_return_pct"],
        buy_and_hold_return_pct=columns["buy_and_hold_return_pct"],
        max_drawdown_pct=columns["max_drawdown_pct"],
        sharpe=columns["sharpe"],
        sortino=columns["sortino"],
        calmar=columns["calmar"],
        round_trips=columns["round_trips"],
        win_rate_pct=columns["win_rate_pct"],
        profit_factor=columns["profit_factor"],
        warnings=columns["warnings_count"],
        deflated_sharpe=columns["deflated_sharpe"],
        attempts=columns["attempts"],
        sweep_id=columns.get("sweep_id"),
    )


def encode_details(record: RunRecord) -> bytes:
    payload: dict[str, Any] = {
        "metrics": None if record.metrics is None else asdict(record.metrics),
        "round_trips": [asdict(trip) for trip in record.round_trips],
        "equity_curve": [asdict(point) for point in record.equity_curve],
        "orders": [asdict(order) for order in record.orders],
        "fills": [asdict(fill) for fill in record.fills],
        "rejected": [asdict(info) for info in record.rejected],
        "logs": list(record.logs),
        "notices": [asdict(notice) for notice in record.notices],
        "futures": record.futures,
        "request_futures": _futures_fields(record.request),
    }
    return zlib.compress(json.dumps(payload, default=str).encode("utf-8"))


def _futures_fields(req: BacktestRequest) -> dict[str, Any]:
    """F25 request settings. They live in the details blob, so the table layout is unchanged;
    runs saved before F25 read as spot."""
    return {
        "market": req.market,
        "leverage": req.leverage,
        "margin_mode": req.margin_mode,
        "position_mode": req.position_mode,
        "trigger_price_type": req.trigger_price_type,
    }


def _futures_request(details: Mapping[str, Any]) -> dict[str, Any]:
    stored = details.get("request_futures") or {}
    return {
        "market": str(stored.get("market", "spot")),
        "leverage": int(stored.get("leverage", 1)),
        "margin_mode": str(stored.get("margin_mode", "ISOLATED")),
        "position_mode": str(stored.get("position_mode", "ONE_WAY")),
        "trigger_price_type": str(stored.get("trigger_price_type", "LAST")),
    }


def decode_details(blob: bytes) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(zlib.decompress(blob).decode("utf-8"))
    return data


# Metrics added by F12. Runs saved by F11 have none of them, so they read as None.
_LATER_METRIC_DEFAULTS: dict[str, Any] = {
    "sharpe_per_period": None,
    "skew": None,
    "kurtosis": None,
    "psr": None,
    "t_stat": None,
    "return_ci_low_pct": None,
    "return_ci_high_pct": None,
    "deflated_sharpe": None,
    "attempts": None,
    "ambiguous_candles": 0,
    "magnifier_resolved": 0,
    "magnifier_missing": 0,
    "magnifier_still_ambiguous": 0,
    "funding_paid": 0.0,
    "funding_received": 0.0,
    "liquidations": 0,
    "max_leverage_used": 0.0,
}


def _metrics_from(stored: dict[str, Any]) -> Metrics:
    data = {**_LATER_METRIC_DEFAULTS, **stored}
    return Metrics(
        **{
            **data,
            "monthly_returns": [MonthReturn(**item) for item in data["monthly_returns"]],
            "yearly_returns": [YearReturn(**item) for item in data["yearly_returns"]],
            "trades_all": TradeStats(**data["trades_all"]),
            "trades_long": TradeStats(**data["trades_long"]),
            "trades_short": TradeStats(**data["trades_short"]),
            "open_round_trip": (
                RoundTrip(**data["open_round_trip"]) if data["open_round_trip"] else None
            ),
        }
    )


def order_from(data: Mapping[str, Any]) -> Order:
    time_in_force = data["time_in_force"]
    return Order(
        order_id=data["order_id"],
        client_order_id=data["client_order_id"],
        symbol=data["symbol"],
        side=Side(data["side"]),
        type=OrderType(data["type"]),
        time_in_force=None if time_in_force is None else TimeInForce(time_in_force),
        orig_qty=Decimal(data["orig_qty"]),
        orig_quote_order_qty=_ndec(data["orig_quote_order_qty"]),
        price=_ndec(data["price"]),
        stop_price=_ndec(data["stop_price"]),
        trailing_delta=data["trailing_delta"],
        status=OrderStatus(data["status"]),
        executed_qty=Decimal(data["executed_qty"]),
        cummulative_quote_qty=Decimal(data["cummulative_quote_qty"]),
        time=data["time"],
        update_time=data["update_time"],
        source=OrderSource(data["source"]),
        source_id=data["source_id"],
        order_list_id=data["order_list_id"],
    )


def fill_from(data: Mapping[str, Any]) -> Fill:
    return Fill(
        trade_id=data["trade_id"],
        order_id=data["order_id"],
        symbol=data["symbol"],
        side=Side(data["side"]),
        price=Decimal(data["price"]),
        qty=Decimal(data["qty"]),
        quote_qty=Decimal(data["quote_qty"]),
        commission=Decimal(data["commission"]),
        commission_asset=data["commission_asset"],
        is_maker=data["is_maker"],
        time=data["time"],
    )


def record_from(
    columns: Mapping[str, Any],
    details: Mapping[str, Any],
    code: str,
) -> RunRecord:
    request = BacktestRequest(
        code=code,
        symbol=columns["symbol"],
        timeframe=columns["timeframe"],
        start=columns["period_start"],
        end=columns["period_end"],
        params=json.loads(columns["params"]),
        initial_quote=Decimal(columns["initial_quote"]),
        slippage_bps=Decimal(columns["slippage_bps"]),
        max_volume_pct=_ndec(columns["max_volume_pct"]),
        bar_magnifier=bool(columns["bar_magnifier"]),
        **_futures_request(details),
        seed=columns["seed"],
        name=columns["name"],
        strategy=columns["strategy"],
        strategy_version=columns["strategy_version"],
    )
    metrics = details["metrics"]
    error = columns["error"]
    return RunRecord(
        run_id=columns["run_id"],
        request=request,
        status=RunStatus(columns["status"]),
        kind=str(columns["kind"]),
        source_run_id=columns["source_run_id"],
        sweep_id=columns.get("sweep_id"),
        quote_asset=columns["quote_asset"],
        fingerprint=columns["fingerprint"],
        bars=columns["bars"],
        gaps=[(gap[0], gap[1]) for gap in json.loads(columns["gaps"])],
        metrics=None if metrics is None else _metrics_from(metrics),
        round_trips=[RoundTrip(**item) for item in details["round_trips"]],
        equity_curve=[
            EquityPoint(time=item["time"], equity=Decimal(item["equity"]))
            for item in details["equity_curve"]
        ],
        orders=[order_from(item) for item in details["orders"]],
        fills=[fill_from(item) for item in details["fills"]],
        rejected=[_error_from(item) for item in details["rejected"]],
        logs=list(details["logs"]),
        warnings=list(json.loads(columns["warnings"])),
        notices=[
            Notice(code=item["code"], message=item["message"], values=dict(item["values"]))
            for item in details.get("notices", [])
        ],
        error=None if error is None else _error_from(json.loads(error)),
        timings=dict(json.loads(columns["timings"])),
        futures=details.get("futures"),
    )
