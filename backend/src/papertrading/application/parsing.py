"""Request text to domain enums: case-insensitive, and the error names the allowed values."""

from enum import StrEnum

from papertrading.domain.errors import shape_error


def parse_member[E: StrEnum](cls: type[E], name: str, value: str) -> E:
    wanted = value.strip().lower()
    for member in cls:
        if str(member.value).lower() == wanted:
            return member
    allowed = ", ".join(str(member.value) for member in cls)
    raise shape_error(name, f"{name} must be one of: {allowed}")


def parse_optional[E: StrEnum](cls: type[E], name: str, value: str | None) -> E | None:
    return None if value is None else parse_member(cls, name, value)
