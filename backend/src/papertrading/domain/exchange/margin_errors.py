from enum import StrEnum

from papertrading.domain.errors import DomainError, ErrorInfo


class MarginErrorCode(StrEnum):
    RULES_INVALID = "margin_rules_invalid"
    LEVERAGE_INVALID = "margin_leverage_invalid"
    ASSET_NOT_ALLOWED = "margin_asset_not_allowed"
    LEVEL_TOO_LOW = "margin_level_too_low"
    REPAY_TOO_LARGE = "margin_repay_too_large"
    COLLATERAL_INSUFFICIENT = "margin_collateral_insufficient"
    NOT_BORROWED = "margin_not_borrowed"
    PRICE_MISSING = "margin_price_missing"
    PRICE_UNAVAILABLE = "margin_price_unavailable"
    LIVE_UNAVAILABLE = "margin_live_unavailable"
    NOT_CROSS = "margin_not_cross"


def margin_error(
    code: MarginErrorCode, message: str, hint: str, location: str | None
) -> DomainError:
    return DomainError(ErrorInfo(code=str(code), message=message, hint=hint, location=location))
