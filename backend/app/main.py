from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .config import get_settings
from .db import init_db
from .routers import auth as auth_router
from .routers import share as share_router
from .routers import stream as stream_router
from .routers import tasks as tasks_router
from .schemas import HealthResponse

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)

VERSION = "0.1.0"
FRONTEND_DIR = Path(__file__).resolve().parent.parent / "static"


def resolve_spa_path(frontend_dir: Path, full_path: str) -> Path | None:
    """Decide which static file (if any) the SPA fallback should serve.

    Pure function so the safety check can be unit-tested without spinning
    up a TestClient.

    Returns
    -------
    Path | None
        - A concrete file path *inside* ``frontend_dir`` if the request
          maps to an existing static asset.
        - ``None`` if the request is empty, escapes the frontend dir via
          ``..``, or doesn't match any file. Callers should respond with
          ``index.html`` so the SPA router can render its own 404.
    """
    if not full_path:
        return None
    try:
        candidate = (frontend_dir / full_path).resolve()
    except (OSError, RuntimeError):
        return None
    resolved_root = frontend_dir.resolve()
    # Path containment check: candidate must be at, or under, the
    # frontend dir. ``is_relative_to`` is Python 3.9+; we already
    # require Python 3.11.
    if not candidate.is_relative_to(resolved_root):
        return None
    if not candidate.is_file():
        return None
    return candidate


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    yield


app = FastAPI(title="Contract Analyzer", version=VERSION, lifespan=lifespan)

settings = get_settings()
if settings.cors_origin_list:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

app.include_router(tasks_router.router)
app.include_router(stream_router.router)
# Public share endpoint — intentionally not behind verify_token.
app.include_router(share_router.router)
# Auth endpoints (register / login / logout / me / change-password).
# Public-facing by design: /register and /login are precisely how clients
# get a session token to use elsewhere.
app.include_router(auth_router.router)


@app.get("/api/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    s = get_settings()
    return HealthResponse(
        status="ok",
        deepseek_configured=bool(s.deepseek_api_key),
        version=VERSION,
    )


# Serve the built frontend (SPA). When the static dir is missing (dev mode),
# we simply expose a hint at "/" and let the dev server handle the UI.
if FRONTEND_DIR.exists():
    app.mount(
        "/assets",
        StaticFiles(directory=FRONTEND_DIR / "assets"),
        name="assets",
    )

    @app.get("/")
    async def root_index() -> FileResponse:
        return FileResponse(FRONTEND_DIR / "index.html")

    # SPA fallback: any non-API path returns index.html.
    #
    # Security: ``full_path`` comes straight from the URL and may contain
    # ``..`` segments after URL-decoding (Starlette's path converter does
    # not normalise them). ``resolve_spa_path`` enforces the containment
    # check; we fall through to ``index.html`` whenever the request
    # doesn't map to a real file *inside* the frontend tree, letting the
    # SPA router render its own 404 page.
    @app.get("/{full_path:path}")
    async def spa_fallback(full_path: str) -> FileResponse:
        if full_path.startswith("api/"):
            # Let FastAPI's normal 404 happen for unknown API paths.
            from fastapi import HTTPException

            raise HTTPException(status_code=404, detail="Not Found")
        target = resolve_spa_path(FRONTEND_DIR, full_path)
        if target is not None:
            return FileResponse(target)
        return FileResponse(FRONTEND_DIR / "index.html")
else:

    @app.get("/")
    async def root_dev() -> dict:
        return {
            "message": "Frontend build not found. Run the Vite dev server on :5173 or build the frontend.",
            "docs": "/docs",
        }
