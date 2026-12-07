import logging
import re

import uvicorn

from papertrading.config import get_settings
from papertrading.main import create_app

TOKEN_PARAM = re.compile(r"token=[^\s&\"]+")


def redact_token(text: str) -> str:
    return TOKEN_PARAM.sub("token=[redacted]", text)


class _RedactToken(logging.Filter):
    """The admin token is printed once, at startup. Access logs must not repeat it."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.args:
            record.args = tuple(
                redact_token(arg) if isinstance(arg, str) else arg for arg in record.args
            )
        return True


def main() -> None:
    settings = get_settings()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("uvicorn.access").addFilter(_RedactToken())
    uvicorn.run(create_app(), host=settings.host, port=settings.port)


if __name__ == "__main__":
    main()
