from enum import StrEnum

from papertrading.domain.errors import DomainError, ErrorInfo


class FuturesErrorCode(StrEnum):
    BRACKET_TABLE = "bracket_table_invalid"
    BRACKET_FILE = "bracket_file_invalid"
    LEVERAGE_INVALID = "leverage_invalid"
    LEVERAGE_ABOVE_BRACKET = "leverage_above_bracket"
    POSITION_INVALID = "position_invalid"
    REDUCE_ONLY_NO_POSITION = "reduce_only_no_position"
    REDUCE_ONLY_GROWS = "reduce_only_grows_position"
    MODE_CHANGE_REFUSED = "mode_change_refused"
    CLOSE_POSITION = "close_position_invalid"


def futures_error(
    code: FuturesErrorCode, message: str, hint: str, location: str | None
) -> DomainError:
    return DomainError(ErrorInfo(code=str(code), message=message, hint=hint, location=location))
