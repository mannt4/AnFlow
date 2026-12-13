"""Lightweight in-process asyncio worker loop for Postgres job queue & proactive sweeps."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import date
from typing import Any

from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager, get_db_manager
from app.ledger.fx_service import FxService
from app.workers.proactive import ProactiveWorkerService
from app.workers.queue import ClaimedJob, JobHandler, PostgresJobQueue

logger = logging.getLogger(__name__)


class BackgroundWorkerRunner:
    """Asyncio worker running inside FastAPI lifespan (zero Redis needed for beta scale)."""

    def __init__(
        self,
        *,
        db: DatabaseManager | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._db = db or get_db_manager()
        self._fx = FxService(settings=self._settings)
        self._queue = PostgresJobQueue(db=self._db)
        self._proactive = ProactiveWorkerService(db=self._db, fx_service=self._fx)
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

    def build_handlers(self) -> dict[str, JobHandler]:
        """Return registered async job handlers for `ingest_jobs.job_type`."""

        async def _handle_ghost_hunt(job: ClaimedJob) -> dict[str, Any]:
            raw_date = job.payload_json.get("as_of_date")
            as_of = date.fromisoformat(str(raw_date)) if raw_date else None
            alerts, discovered = await self._proactive.run_ghost_subscription_hunter(
                user_id=job.user_id, as_of_date=as_of
            )
            return {
                "alerts_created": len(alerts),
                "obligations_discovered": discovered,
            }

        async def _handle_weekly_digest(job: ClaimedJob) -> dict[str, Any]:
            raw_date = job.payload_json.get("as_of_date")
            as_of = date.fromisoformat(str(raw_date)) if raw_date else None
            digest = await self._proactive.generate_weekly_digest(
                user_id=job.user_id, as_of_date=as_of
            )
            return {
                "digest_created": digest is not None,
                "alert_id": str(digest.id) if digest is not None else None,
            }

        async def _handle_fx_sync(job: ClaimedJob) -> dict[str, Any]:
            base = str(job.payload_json.get("base_currency", "USD"))
            async with self._db.tenant_session(job.user_id) as session:
                quotes = await self._fx.sync_daily_rates(session, base_currency=base)
            return {"synced_pairs": len(quotes), "base_currency": base}

        return {
            "ghost_subscription_hunt": _handle_ghost_hunt,
            "weekly_digest": _handle_weekly_digest,
            "fx_sync": _handle_fx_sync,
        }

    async def process_pending_jobs(self, *, max_jobs: int = 20) -> int:
        """Drain up to `max_jobs` ready queued jobs immediately (useful in tests & cron)."""
        handlers = self.build_handlers()
        processed = 0
        for _ in range(max_jobs):
            outcome = await self._queue.process_one(handlers)
            if outcome is None:
                break
            processed += 1
        return processed

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._loop(), name="anflow-background-worker")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _loop(self) -> None:
        interval = max(1, self._settings.worker_poll_interval_seconds)
        logger.info("AnFlow background worker started (poll_interval=%ss)", interval)
        while not self._stop_event.is_set():
            try:
                await self.process_pending_jobs(max_jobs=10)
            except Exception as exc:
                logger.warning("Background worker tick error: %s", exc)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=float(interval))
            except TimeoutError:
                continue
