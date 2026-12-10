"""F28 margin rules: the hourly interest, the liquidation fee, and the margin-call and liquidation
ratios per mode and leverage. A data file (margin_rules.json in data_dir), read when an account is
opened; an account keeps the values it was opened with.

The defaults are approximate, not Binance's: the hourly rate is a fixture, and the isolated
margin-call ratios are to confirm. A tier marked approximate is checked in the Binance UI before
use. The cross ratios and the 2% fee are read from Binance's margin FAQ."""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from papertrading.domain.errors import DomainError, fmt_decimal
from papertrading.domain.exchange.futures import MarginMode
from papertrading.domain.exchange.margin_errors import MarginErrorCode, margin_error

_ZERO = Decimal("0")
_ONE = Decimal("1")


@dataclass(frozen=True, slots=True)
class Tier:
    leverage: int
    margin_call: Decimal
    liquidation: Decimal
    approximate: bool


@dataclass(frozen=True, slots=True)
class MarginRules:
    version: str
    approximate: bool
    hourly_rate: Decimal
    liquidation_fee: Decimal
    tiers: Mapping[MarginMode, tuple[Tier, ...]]

    def tier(self, mode: MarginMode, leverage: int) -> Tier:
        for tier in self.tiers.get(mode, ()):
            if tier.leverage == leverage:
                return tier
        allowed = ", ".join(str(t.leverage) for t in self.tiers.get(mode, ()))
        raise margin_error(
            MarginErrorCode.LEVERAGE_INVALID,
            f"{mode} margin has no {leverage}x tier.",
            f"use one of: {allowed}",
            "leverage",
        )


def _file_error(hint: str, location: str) -> DomainError:
    return margin_error(
        MarginErrorCode.RULES_INVALID, "Margin rules file is invalid.", hint, location
    )


def _mapping(raw: object, location: str) -> Mapping[str, object]:
    if not isinstance(raw, Mapping):
        raise _file_error("expected a JSON object", location)
    return {str(k): v for k, v in raw.items()}  # type: ignore[misc]


def _number(raw: object, location: str) -> Decimal:
    if isinstance(raw, bool) or not isinstance(raw, str | int | float):
        raise _file_error('expected a number as a string, such as "0.01"', location)
    try:
        value = Decimal(str(raw))
    except InvalidOperation:
        raise _file_error(f"{raw!r} is not a number", location) from None
    if not value.is_finite():
        raise _file_error("expected a finite number", location)
    return value


def _flag(raw: object, location: str) -> bool:
    if not isinstance(raw, bool):
        raise _file_error("expected true or false", location)
    return raw


def _tier(mode: str, leverage: str, raw: object) -> Tier:
    where = f"{mode}.{leverage}"
    if not leverage.isdigit() or int(leverage) < 1:
        raise _file_error("the leverage key must be a whole number of at least 1", where)
    obj = _mapping(raw, where)
    return Tier(
        leverage=int(leverage),
        margin_call=_number(obj.get("margin_call"), f"{where}.margin_call"),
        liquidation=_number(obj.get("liquidation"), f"{where}.liquidation"),
        approximate=_flag(obj.get("approximate"), f"{where}.approximate"),
    )


def _check_tier(mode: MarginMode, tier: Tier) -> None:
    where = f"tiers.{mode}.{tier.leverage}"
    if not _ONE < tier.liquidation < tier.margin_call:
        raise _file_error("expected 1 < liquidation < margin_call", where)


def _check_rates(hourly: Decimal, fee: Decimal) -> None:
    if not _ZERO <= hourly < _ONE:
        raise _file_error("the hourly rate must be from 0 up to below 1", "hourly_rate")
    if not _ZERO <= fee < _ONE:
        raise _file_error("the liquidation fee must be from 0 up to below 1", "liquidation_fee")


def load_margin_rules(data: object) -> MarginRules:
    root = _mapping(data, "root")
    version = root.get("version")
    if not isinstance(version, str):
        raise _file_error("expected a version string", "version")
    hourly = _number(root.get("hourly_rate"), "hourly_rate")
    fee = _number(root.get("liquidation_fee"), "liquidation_fee")
    _check_rates(hourly, fee)
    tiers: dict[MarginMode, tuple[Tier, ...]] = {}
    raw_modes = _mapping(root.get("tiers"), "tiers")
    for mode_name, raw_mode in raw_modes.items():
        mode = _mode(mode_name)
        rows = _mapping(raw_mode, f"tiers.{mode_name}")
        found = tuple(_tier(mode_name, lev, raw) for lev, raw in rows.items())
        for tier in found:
            _check_tier(mode, tier)
        tiers[mode] = tuple(sorted(found, key=lambda t: t.leverage))
    approximate = _flag(root.get("approximate"), "approximate")
    return MarginRules(version, approximate, hourly, fee, tiers)


def _mode(name: str) -> MarginMode:
    try:
        return MarginMode(name)
    except ValueError:
        raise _file_error("expected CROSS or ISOLATED", f"tiers.{name}") from None


def parse_margin_rules(text: str) -> MarginRules:
    try:
        data: object = json.loads(text)
    except json.JSONDecodeError as exc:
        raise _file_error(f"not valid JSON: {exc.msg}", "root") from None
    return load_margin_rules(data)


DEFAULT_MARGIN_DATA: dict[str, object] = {
    "version": "approx-2026-12",
    "approximate": True,
    "hourly_rate": "0.0001",
    "liquidation_fee": "0.02",
    "tiers": {
        "CROSS": {
            "3": {"margin_call": "1.3", "liquidation": "1.1", "approximate": False},
            "5": {"margin_call": "1.16", "liquidation": "1.1", "approximate": False},
        },
        "ISOLATED": {
            "3": {"margin_call": "1.2", "liquidation": "1.18", "approximate": True},
            "5": {"margin_call": "1.17", "liquidation": "1.15", "approximate": True},
            "10": {"margin_call": "1.08", "liquidation": "1.05", "approximate": True},
        },
    },
}


def default_margin_rules() -> MarginRules:
    return load_margin_rules(DEFAULT_MARGIN_DATA)


def margin_rules_to_data(rules: MarginRules) -> dict[str, object]:
    """The JSON shape of the rules file (the inverse of load_margin_rules)."""
    tiers: dict[str, object] = {}
    for mode, rows in sorted(rules.tiers.items(), key=lambda item: str(item[0])):
        tiers[str(mode)] = {
            str(t.leverage): {
                "margin_call": fmt_decimal(t.margin_call),
                "liquidation": fmt_decimal(t.liquidation),
                "approximate": t.approximate,
            }
            for t in rows
        }
    return {
        "version": rules.version,
        "approximate": rules.approximate,
        "hourly_rate": fmt_decimal(rules.hourly_rate),
        "liquidation_fee": fmt_decimal(rules.liquidation_fee),
        "tiers": tiers,
    }
