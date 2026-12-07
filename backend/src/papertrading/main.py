from fastapi import FastAPI

from papertrading import __version__


def create_app() -> FastAPI:
    app = FastAPI(title="Paper Trading", version=__version__)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    return app
