"""Parse a time given as milliseconds, a string of digits or an ISO date (UTC)."""

from datetime import UTC, datetime

from papertrading.application.runs import invalid_request


def parse_time(value: str | int, name: str) -> int:
    """Milliseconds since the epoch, from an int or a string of digits or an ISO date (UTC)."""
    if isinstance(value, int):
        return value
    text = value.strip()
    if text.isdigit():
        return int(text)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise invalid_request(
            name, "use an ISO date such as 2026-01-31 or milliseconds since the epoch"
        ) from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return int(parsed.timestamp() * 1000)
