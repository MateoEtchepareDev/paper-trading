"""F28 phase A margin tools: the cross account, or the isolated account of a USDT pair. Four tools
(transfer_margin, borrow, repay, get_margin_account). Results are short text lines; the structured
part carries the same numbers."""

from decimal import Decimal, InvalidOperation
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult

from papertrading.adapters.inbound.mcp.tools import (
    ToolFailure,
    _text,
    reports_failures,
    tool_errors,
)
from papertrading.application.margin import MarginService, MarginSpec
from papertrading.application.parsing import parse_member
from papertrading.domain.errors import shape_error
from papertrading.domain.exchange.futures import MarginMode

_ZERO = Decimal("0")
DIRECTIONS = {"to_margin": True, "to_spot": False}


def _amount(value: str) -> Decimal:
    try:
        amount = Decimal(value)
    except (InvalidOperation, ValueError):
        raise ToolFailure(
            shape_error("amount", "amount must be a number, such as 0.5").info
        ) from None
    if not amount.is_finite() or amount <= _ZERO:
        raise ToolFailure(shape_error("amount", "amount must be greater than 0").info)
    return amount


def _spec(mode: str, symbol: str | None, leverage: int | None) -> MarginSpec:
    return MarginSpec(
        mode=parse_member(MarginMode, "mode", mode),
        leverage=leverage,
        symbol=None if symbol is None else symbol.strip().upper(),
    )


def _line(view: dict[str, Any]) -> str:
    if not view["open"]:
        return f"{view['owner']} is not open yet; a transfer or a borrow opens it"
    head = f"{view['owner']} {view['status']}; level {view['level'] or 'none'}"
    margin = (
        f"margin call at level {view['margin_call_level']}, "
        f"liquidation at {view['liquidation_level']}"
    )
    collateral = ", ".join(f"{q} {a}" for a, q in view["collateral"].items()) or "none"
    debt = (
        ", ".join(
            f"{v['principal']} {a} + {v['interest']} interest" for a, v in view["loans"].items()
        )
        or "none"
    )
    return f"{head}; {margin}; collateral {collateral}; owed {debt}"


class MarginTools:
    def __init__(self, margin: MarginService) -> None:
        self._margin = margin

    def register(self, server: FastMCP) -> None:
        server.add_tool(
            self.get_margin_account,
            name="get_margin_account",
            description="The margin account (cross, or isolated for a USDT pair): status, margin "
            "level, the margin-call and liquidation levels and the prices that reach them, "
            "collateral, borrowed amounts with the interest accrued, and the lowest level seen. "
            "Interest is charged per started hour.",
        )
        server.add_tool(
            self.transfer_margin,
            name="transfer_margin",
            description="Move an asset between the spot wallet and the margin account. "
            "direction: to_margin or to_spot. A transfer out is refused if it leaves the margin "
            "level at or under the margin call.",
        )
        server.add_tool(
            self.borrow,
            name="borrow",
            description="Borrow an asset into the margin account (hourly interest). Refused if "
            "the margin level would be at or under the margin call.",
        )
        server.add_tool(
            self.repay,
            name="repay",
            description="Repay a borrowed asset from the margin account: interest first, then "
            "principal. Refused above the amount owed.",
        )

    @reports_failures
    async def get_margin_account(
        self,
        mode: str = "CROSS",
        symbol: str | None = None,
        leverage: int | None = None,
    ) -> CallToolResult:
        with tool_errors():
            view = await self._margin.view(_spec(mode, symbol, leverage))
        return _text(_line(view), view)

    @reports_failures
    async def transfer_margin(
        self,
        asset: str,
        amount: str,
        direction: str,
        mode: str = "CROSS",
        symbol: str | None = None,
        leverage: int | None = None,
    ) -> CallToolResult:
        with tool_errors():
            if direction not in DIRECTIONS:
                raise ToolFailure(
                    shape_error("direction", "direction is to_margin or to_spot").info
                )
            view = await self._margin.transfer(
                _spec(mode, symbol, leverage), asset.upper(), _amount(amount), DIRECTIONS[direction]
            )
        return _text(f"transferred {direction} {asset.upper()}; {_line(view)}", view)

    @reports_failures
    async def borrow(
        self,
        asset: str,
        amount: str,
        mode: str = "CROSS",
        symbol: str | None = None,
        leverage: int | None = None,
    ) -> CallToolResult:
        with tool_errors():
            view = await self._margin.borrow(
                _spec(mode, symbol, leverage), asset.upper(), _amount(amount)
            )
        return _text(f"borrowed {amount} {asset.upper()}; {_line(view)}", view)

    @reports_failures
    async def repay(
        self,
        asset: str,
        amount: str,
        mode: str = "CROSS",
        symbol: str | None = None,
        leverage: int | None = None,
    ) -> CallToolResult:
        with tool_errors():
            view = await self._margin.repay(
                _spec(mode, symbol, leverage), asset.upper(), _amount(amount)
            )
        return _text(f"repaid {amount} {asset.upper()}; {_line(view)}", view)
