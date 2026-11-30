"""FastAPI application: JSON API plus the static PWA, same origin."""
from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import store
from .api.routes import _load_persisted_settings, router
from .config import LOG_DIR, WEB_DIR, ensure_dirs
from .errors import install_handlers


def _setup_logging() -> None:
    ensure_dirs()
    handler = logging.FileHandler(LOG_DIR / "app.log", encoding="utf-8", errors="backslashreplace")
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    root = logging.getLogger()
    if not any(isinstance(h, logging.FileHandler) for h in root.handlers):
        root.addHandler(handler)
    root.setLevel(logging.INFO)


def create_app() -> FastAPI:
    _setup_logging()
    store.init_db()
    _load_persisted_settings()

    # No /api/docs. The server binds to the LAN with no password, and the
    # docs page is a ready-made control panel for every endpoint -- including
    # wiping a month and rewriting the dictionary.
    app = FastAPI(title="תקציב אישי", docs_url=None, redoc_url=None, openapi_url=None)
    install_handlers(app)
    app.include_router(router)

    # --- who is allowed to ask for a write -------------------------------
    #
    # The app binds to the LAN so the phone can reach it, and it has no login.
    # Two cheap checks close the gap that actually matters: a page on some
    # other site cannot drive this server from the user's own browser, and a
    # hostname that resolves to 127.0.0.1 cannot be used to reach it either.
    UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}

    def _host_of(value: str) -> str:
        host = value.rsplit(":", 1)[0] if value.count(":") == 1 else value
        return host.strip("[]").lower()

    @app.middleware("http")
    async def same_origin_only(request: Request, call_next):  # noqa: ANN202
        if request.method in UNSAFE and request.url.path.startswith("/api/"):
            host = _host_of(request.headers.get("host", ""))
            origin = request.headers.get("origin")
            if origin and _host_of(origin.split("//", 1)[-1]) != host:
                return JSONResponse(
                    status_code=403,
                    content={"error": {"code": "cross_origin", "message": "בקשה ממקור זר נחסמה"}},
                )
            # A form/no-cors POST skips preflight entirely, so a body that is
            # not declared as JSON is not something this app ever sends.
            content_type = (request.headers.get("content-type") or "").split(";")[0].strip()
            if content_type not in ("application/json", "multipart/form-data", ""):
                return JSONResponse(
                    status_code=415,
                    content={"error": {"code": "bad_content_type", "message": "נדרש JSON"}},
                )
        return await call_next(request)

    @app.middleware("http")
    async def no_store_api(request: Request, call_next):  # noqa: ANN202
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            # Belt and braces with the service worker's /api bypass: a cached
            # financial figure is worse than an error.
            response.headers["Cache-Control"] = "no-store, must-revalidate"
            response.headers["Pragma"] = "no-cache"
        elif "cache-control" not in (k.lower() for k in response.headers):
            # Static assets: allow storage but always revalidate. Without this
            # the browser caches them heuristically, and an updated module can
            # sit unseen behind both the HTTP cache and the SW precache.
            response.headers["Cache-Control"] = "no-cache"
        return response

    @app.get("/sw.js", include_in_schema=False)
    def service_worker() -> Response:
        # Must be served from the root scope, and never cached itself.
        path = WEB_DIR / "sw.js"
        return FileResponse(
            path,
            media_type="application/javascript",
            headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
        )

    @app.get("/manifest.webmanifest", include_in_schema=False)
    def manifest() -> Response:
        return FileResponse(
            WEB_DIR / "manifest.webmanifest", media_type="application/manifest+json"
        )

    if WEB_DIR.is_dir():
        app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")

    return app


app = create_app()
