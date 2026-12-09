"""SandboxPort on top of the F09 socket client: one connection per strategy session."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from decimal import ROUND_DOWN, Decimal
from typing import Any

from papertrading.adapters.outbound.sandbox.client import (
    SandboxClient,
    SandboxError,
    SandboxUnavailable,
)
from papertrading.domain.engine.step import FuturesView, PortfolioView
from papertrading.domain.errors import DomainError, ErrorInfo
from papertrading.domain.exchange.futures_account import PositionView
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.models import Candle, Fill, Order
from pt_protocol.address import Address
from pt_protocol.messages import Candle as WireCandle


def _dec(value: Decimal) -> str:
    return format(value, "f")


def _error_info(exc: SandboxError) -> ErrorInfo:
    details = {} if exc.line is None else {"line": str(exc.line)}
    return ErrorInfo(
        code=exc.code,
        message=exc.message,
        hint=exc.hint,
        location="strategy",
        details=details,
    )


def _unavailable(exc: SandboxUnavailable) -> DomainError:
    return DomainError(
        ErrorInfo(
            code="sandbox_unavailable",
            message=str(exc),
            hint=(
                "start the sandbox: docker compose up sandbox, "
                "or set PT_SANDBOX_PORT for a host sandbox"
            ),
        )
    )


def symbol_payload(info: SymbolInfo) -> dict[str, Any]:
    notional = info.notional.min_notional if info.notional is not None else Decimal(0)
    return {
        "base": info.base_asset,
        "quote": info.quote_asset,
        "tick": _dec(info.price_filter.tick_size),
        "step": _dec(info.lot_size.step_size),
        "min_qty": _dec(info.lot_size.min_qty),
        "min_notional": _dec(notional),
    }


def candle_payload(candle: Candle) -> dict[str, Any]:
    return {
        "t": candle.t,
        "o": candle.o,
        "h": candle.h,
        "l": candle.l,
        "c": candle.c,
        "v": candle.v,
    }


def _order_payload(order: Order) -> dict[str, object]:
    return {
        "order_id": order.order_id,
        "client_order_id": order.client_order_id,
        "symbol": order.symbol,
        "side": str(order.side),
        "type": str(order.type),
        "time_in_force": None if order.time_in_force is None else str(order.time_in_force),
        "orig_qty": float(order.orig_qty),
        "executed_qty": float(order.executed_qty),
        "price": None if order.price is None else float(order.price),
        "stop_price": None if order.stop_price is None else float(order.stop_price),
        "trailing_delta": order.trailing_delta,
        "status": str(order.status),
    }


def _fill_payload(fill: Fill) -> dict[str, object]:
    return {
        "trade_id": fill.trade_id,
        "order_id": fill.order_id,
        "symbol": fill.symbol,
        "side": str(fill.side),
        "price": float(fill.price),
        "qty": float(fill.qty),
        "quote_qty": float(fill.quote_qty),
        "commission": float(fill.commission),
        "commission_asset": fill.commission_asset,
        "is_maker": fill.is_maker,
        "time": fill.time,
    }


def whole_steps(amount: Decimal, step: Decimal) -> Decimal:
    """Round down to whole lot steps: dust below one step cannot be sold, so it is not reported."""
    if step <= 0:
        return amount
    return (amount / step).to_integral_value(rounding=ROUND_DOWN) * step


def _position_payload(view: PositionView) -> dict[str, object]:
    return {
        "symbol": view.symbol,
        "side": str(view.side),
        "size": float(view.size),
        "entry": float(view.entry),
        "mark": float(view.mark),
        "unrealised_pnl": float(view.unrealised),
        "liquidation_price": None
        if view.liquidation_price is None
        else float(view.liquidation_price),
        "margin_ratio": float(view.margin_ratio),
        "leverage": view.leverage,
        "margin": float(view.margin),
    }


def _futures_payload(futures: FuturesView) -> dict[str, object]:
    return {
        "positions": [_position_payload(view) for view in futures.positions],
        "funding": float(futures.funding),
        "liquidations": [
            {"side": str(event.side), "size": float(event.size), "price": float(event.price)}
            for event in futures.liquidations
        ],
    }


def portfolio_payload(view: PortfolioView, step: Decimal) -> dict[str, object]:
    payload: dict[str, object] = {
        "position": float(whole_steps(view.base_total, step)),
        "base_free": float(whole_steps(view.base_free, step)),
        "cash": float(view.quote_free),
        "equity": float(view.equity),
        "open_orders": [_order_payload(order) for order in view.open_orders],
        "fills": [_fill_payload(fill) for fill in view.new_fills],
        "rejected": [
            {"code": info.code, "message": info.message, "hint": info.hint}
            for info in view.rejected
        ],
    }
    if view.futures is not None:
        payload["futures"] = _futures_payload(view.futures)
    return payload


class SandboxSessionAdapter:
    def __init__(
        self,
        client: SandboxClient,
        params: Mapping[str, object],
        warmup: int,
        step: Decimal,
    ) -> None:
        self._client = client
        self._step = step
        self.params: Mapping[str, object] = params
        self.warmup = warmup

    async def step(
        self, candle: Candle, view: PortfolioView
    ) -> tuple[list[dict[str, object]], list[str]]:
        wire = WireCandle(
            t=candle.t,
            o=candle.o,
            h=candle.h,
            l=candle.l,
            c=candle.c,
            v=candle.v,
            portfolio=portfolio_payload(view, self._step),
        )
        try:
            reply = await self._client.send_candle(wire)
        except SandboxError as exc:
            raise DomainError(_error_info(exc)) from exc
        except SandboxUnavailable as exc:
            raise _unavailable(exc) from exc
        return list(reply.intents), list(reply.logs)

    async def close(self) -> None:
        await self._client.close()


class SandboxPortAdapter:
    def __init__(self, address: Address | str) -> None:
        self._address = address

    async def open(
        self,
        code: str,
        params: Mapping[str, object],
        symbol: SymbolInfo,
        seed: int,
        warmup: Sequence[Candle],
        limits: Mapping[str, int],
    ) -> SandboxSessionAdapter:
        client = SandboxClient(self._address)
        try:
            ready = await client.open(
                uuid.uuid4().hex,
                code,
                dict(params),
                symbol=symbol_payload(symbol),
                seed=seed,
                limits=dict(limits),
                warmup=[candle_payload(c) for c in warmup],
            )
        except SandboxError as exc:
            await client.close()
            raise DomainError(_error_info(exc)) from exc
        except SandboxUnavailable as exc:
            await client.close()
            raise _unavailable(exc) from exc
        step = symbol.lot_size.step_size
        return SandboxSessionAdapter(client, dict(ready.params), ready.warmup_needed, step)
