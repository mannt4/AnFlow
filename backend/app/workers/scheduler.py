"""Lightweight in-process asyncio worker loop for Postgres job queue & proactive sweeps."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import delete

from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager, get_db_manager
from app.db.models import User
from app.ledger.fx_service import FxService
from app.workers.proactive import ProactiveWorkerService
from app.workers.queue import ClaimedJob, JobHandler, PostgresJobQueue

logger = logging.getLogger(__name__)

_GUEST_CLEANUP_INTERVAL_SECONDS = 3600.0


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
        self._last_guest_cleanup_at: float = 0.0

    async def cleanup_stale_guests(self, *, max_age_days: int = 7) -> int:
        """Purge unclaimed ephemeral guest users (`is_guest=True`) older than `max_age_days`."""
        cutoff = datetime.now(UTC) - timedelta(days=max(0, int(max_age_days)))
        async with self._db.admin_session() as session:
            result = await session.execute(
                delete(User).where(
                    User.settings_json.contains({"is_guest": True}),
                    User.created_at < cutoff,
                )
            )
            deleted_count = int(result.rowcount or 0)  # type: ignore[attr-defined]
        if deleted_count > 0:
            logger.info(
                "Purged %d stale unclaimed guest user(s) older than %d day(s)",
                deleted_count,
                max_age_days,
            )
        return deleted_count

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

        async def _handle_guest_cleanup(job: ClaimedJob) -> dict[str, Any]:
            max_age = int(job.payload_json.get("max_age_days", 7) or 7)
            purged = await self.cleanup_stale_guests(max_age_days=max_age)
            return {"purged_guests": purged, "max_age_days": max_age}

        return {
            "ghost_subscription_hunt": _handle_ghost_hunt,
            "weekly_digest": _handle_weekly_digest,
            "fx_sync": _handle_fx_sync,
            "cleanup_stale_guests": _handle_guest_cleanup,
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
                now_mono = time.monotonic()
                if now_mono - self._last_guest_cleanup_at >= _GUEST_CLEANUP_INTERVAL_SECONDS:
                    await self.cleanup_stale_guests(max_age_days=7)
                    self._last_guest_cleanup_at = now_mono
            except Exception as exc:
                logger.warning("Background worker tick error: %s", exc)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=float(interval))
            except TimeoutError:
                continue
