"""AnFlow FastAPI application entry point."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api.agent import router as agent_router
from app.api.auth import router as auth_router
from app.api.hitl import router as hitl_router
from app.api.ingest import router as ingest_router
from app.api.ledger import router as ledger_router
from app.api.metrics import router as metrics_router
from app.api.onboarding import router as onboarding_router
from app.api.sandbox import router as sandbox_router
from app.core.config import get_settings
from app.core.database import close_db_manager, get_db_manager
from app.core.errors import StructuredHTTPException
from app.workers.scheduler import BackgroundWorkerRunner


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    worker: BackgroundWorkerRunner | None = None
    if settings.enable_background_worker:
        worker = BackgroundWorkerRunner(db=get_db_manager(), settings=settings)
        worker.start()
    try:
        yield
    finally:
        if worker is not None:
            await worker.stop()
        await close_db_manager()


def create_app() -> FastAPI:
    app = FastAPI(
        title="AnFlow API",
        version="0.3.0",
        description=(
            "Privacy-First, Zero-Touch Multi-Currency AI Personal Finance Agent "
            "(Pillars 1–4: Privacy Gate, Self-Healing Extraction, Entity Resolution, "
            "Active-Learning pgvector Memory, Multi-Currency Safe-to-Spend Ledger, "
            "LangGraph Financial Agent, Sandboxed Safe SQL & Proactive Worker)."
        ),
        lifespan=lifespan,
    )

    settings = get_settings()
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_origin_regex=settings.cors_allow_origin_regex or None,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(StructuredHTTPException)
    async def structured_http_exception_handler(
        _request: Request, exc: StructuredHTTPException
    ) -> JSONResponse:
        content = {"detail": exc.detail, "code": exc.code, **exc.extra}
        return JSONResponse(
            status_code=exc.status_code,
            content=content,
            headers=exc.headers or None,
        )

    @app.get("/health", tags=["system"])
    async def health_check() -> dict[str, str]:
        db = get_db_manager()
        async with db.app_engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return {"status": "ok", "service": "anflow-backend"}

    app.include_router(auth_router)
    app.include_router(onboarding_router)
    app.include_router(ingest_router)
    app.include_router(ledger_router)
    app.include_router(hitl_router)
    app.include_router(agent_router)
    app.include_router(sandbox_router)
    app.include_router(metrics_router)
    return app


app = create_app()
