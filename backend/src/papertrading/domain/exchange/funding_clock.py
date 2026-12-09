"""F25 funding times: every 8 hours on the UTC clock (00:00, 08:00 and 16:00), as Binance
charges them for most USDⓈ-M contracts. Pure: no clock is read here."""

FUNDING_EVERY_MS = 8 * 60 * 60 * 1000


def funding_times_between(after: int, upto: int, every: int = FUNDING_EVERY_MS) -> list[int]:
    """The funding times t with after < t <= upto, in order."""
    if every <= 0:
        raise ValueError("the funding interval must be positive")
    if upto <= after:
        return []
    first = (after // every + 1) * every
    return list(range(first, upto + 1, every))
