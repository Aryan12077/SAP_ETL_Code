"""FastAPI entry point.

    cd portal\\backend
    run_api.bat            (or: python -m uvicorn portal_api.main:app --host 127.0.0.1 --port 8010)

The Vite dev server proxies /api to http://127.0.0.1:8010 (PORTAL_API_PORT), so the browser never
talks to SAP or PostgreSQL directly.
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from logging.handlers import RotatingFileHandler

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from . import __version__
from .errors import install_handlers
from .portal import Portal
from .routes import router
from .settings import BACKEND_DIR, load_settings


def _logging() -> None:
    logs = BACKEND_DIR / "logs"
    logs.mkdir(exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    root = logging.getLogger("portal_api")
    if root.handlers:
        return
    root.setLevel(logging.INFO)
    fh = RotatingFileHandler(logs / "portal_api.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    root.addHandler(fh)
    root.addHandler(sh)


def create_app(portal: Portal | None = None) -> FastAPI:
    settings = portal.settings if portal else load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if app.state.portal is None:
            _logging()
            app.state.portal = Portal(settings)
        p: Portal = app.state.portal
        if p.settings.seed_from_env:
            p.seed_from_env()
        p.runner.recover()
        if p.settings.scheduler:
            p.scheduler.start()
        logging.getLogger("portal_api").info(
            "Portal API %s started — PICFARE root %s, gateways %s, store %s",
            __version__, p.settings.picfare_root, p.settings.gateway_mode,
            p.settings.store_path if p.settings.store == "json" else p.settings.store)
        yield
        p.scheduler.stop()

    app = FastAPI(title="PICFARE SAP → PostgreSQL Portal API", version=__version__, lifespan=lifespan,
                  docs_url="/api/docs", openapi_url="/api/openapi.json")
    app.state.portal = portal
    # Only needed when the UI is not served through the Vite proxy / same origin.
    app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_credentials=True,
                       allow_methods=["*"], allow_headers=["*"])
    install_handlers(app)
    app.include_router(router)
    return app


app = create_app()
