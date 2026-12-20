"""Serves the built React single-page app for `/`, `/account` and `/connect`."""

from pathlib import Path

from starlette.requests import Request
from starlette.responses import FileResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from openhexa.companion.server.api.common import SPA_HEADERS
from openhexa.companion.server.config import Config

# Bundled frontend location inside the installed server package (built in Docker).
_PACKAGED_FRONTEND = Path(__file__).resolve().parent.parent / "static" / "app"
# Repository checkout location when running from source after `npm run build`.
_REPO_FRONTEND = Path(__file__).resolve().parents[5] / "frontend" / "dist"


class SpaRoutes:
    """Serves static frontend assets and `index.html` for browser navigation routes."""

    def __init__(self, config: Config, dist_dir: Path | None = None) -> None:
        self._config = config
        self._dist = dist_dir or _find_dist_dir()

    def routes(self) -> list[Route | Mount]:
        routes: list[Route | Mount] = [
            Route("/", self.home, methods=["GET"]),
            Route("/account", self.index, methods=["GET"]),
            Route("/connect", self.index, methods=["GET"]),
            Route("/favicon.png", self.asset, methods=["GET"]),
            Route("/logo.svg", self.asset, methods=["GET"]),
        ]
        if self._dist is not None and (self._dist / "assets").is_dir():
            routes.append(
                Mount("/assets", StaticFiles(directory=self._dist / "assets"), name="assets")
            )
        return routes

    async def home(self, _request: Request) -> Response:
        """Send visitors of the service root straight to the account page."""
        return RedirectResponse(f"{self._config.public_url}/account", headers=SPA_HEADERS)

    async def index(self, _request: Request) -> Response:
        if self._dist is None or not (self._dist / "index.html").is_file():
            return PlainTextResponse(
                "Frontend not built. Run `npm run build` in `frontend/`.",
                status_code=503,
                headers=SPA_HEADERS,
            )
        return FileResponse(self._dist / "index.html", headers=SPA_HEADERS)

    async def asset(self, request: Request) -> Response:
        name = request.url.path.lstrip("/")
        if self._dist is not None and (target := self._dist / name).is_file():
            return FileResponse(target)
        return PlainTextResponse("Not found", status_code=404)


def _find_dist_dir() -> Path | None:
    for candidate in (_PACKAGED_FRONTEND, _REPO_FRONTEND):
        if (candidate / "index.html").is_file():
            return candidate
    return None
