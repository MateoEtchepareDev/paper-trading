import uvicorn

from papertrading.config import get_settings
from papertrading.main import create_app


def main() -> None:
    settings = get_settings()
    uvicorn.run(create_app(), host=settings.host, port=settings.port)


if __name__ == "__main__":
    main()
