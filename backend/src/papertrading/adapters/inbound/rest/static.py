"""Serves the built web app (web/dist) with an SPA fallback. Hashed assets are cached for a year;
index.html is never cached. The API, MCP and health paths are never answered with the app."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, Response
from starlette.exceptions import HTTPException

RESERVED_PREFIXES = frozenset({"api", "mcp", "health"})
ASSET_PREFIX = "assets/"
IMMUTABLE = "public, max-age=31536000, immutable"
NO_CACHE = "no-cache"
NO_STORE = "no-store"


def default_web_dist() -> Path:
    """The web/dist folder of this checkout (backend/src/papertrading/adapters/inbound/rest)."""
    return Path(__file__).resolve().parents[6] / "web" / "dist"


def served_root(dist: Path) -> Path | None:
    """The resolved folder to serve, or None when it has no index.html (API only)."""
    if not (dist / "index.html").is_file():
        return None
    return dist.resolve()


def index_response(root: Path) -> FileResponse:
    return FileResponse(root / "index.html", headers={"Cache-Control": NO_STORE})


def _inside(root: Path, path: str) -> Path | None:
    candidate = (root / path).resolve()
    if candidate.is_file() and candidate.is_relative_to(root):
        return candidate
    return None


def install_web(app: FastAPI, root: Path | None) -> None:
    """Adds the fallback route. Call after the /mcp mount so the mount keeps its paths."""
    app.state.web_root = root
    if root is None:
        return

    @app.get("/{path:path}", include_in_schema=False, response_model=None)
    def serve(path: str) -> Response:
        if path.split("/", 1)[0] in RESERVED_PREFIXES:
            raise HTTPException(status_code=404)
        target = _inside(root, path)
        if target is not None:
            cache = IMMUTABLE if path.startswith(ASSET_PREFIX) else NO_CACHE
            return FileResponse(target, headers={"Cache-Control": cache})
        if path.startswith(ASSET_PREFIX):
            raise HTTPException(status_code=404)
        return index_response(root)
