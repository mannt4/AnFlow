"""AnFlow FastAPI application entry point."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy import text

from app.api.ingest import router as ingest_router
from app.core.config import get_settings
from app.core.database import close_db_manager, get_db_manager


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    yield
    await close_db_manager()


def create_app() -> FastAPI:
    app = FastAPI(
        title="AnFlow API",
        version="0.1.0",
        description=(
            "Privacy-First, Zero-Touch Multi-Currency AI Personal Finance Agent "
            "(Milestone 1: Privacy Gate, LiteLLM Gateway, Declarative Template Engine "
            "& Multimodal Extraction)."
        ),
        lifespan=lifespan,
    )

    @app.get("/health", tags=["system"])
    async def health_check() -> dict[str, str]:
        db = get_db_manager()
        async with db.app_engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return {"status": "ok", "service": "anflow-backend"}

    app.include_router(ingest_router)
    return app


app = create_app()
