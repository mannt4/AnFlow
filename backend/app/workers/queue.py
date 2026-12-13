"""PostgreSQL-backed async job queue using `ingest_jobs` and `FOR UPDATE SKIP LOCKED`."""

from __future__ import annotations

import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select, text

from app.core.database import DatabaseManager, get_db_manager
from app.db.models import IngestJob


class ClaimedJob(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    channel: str
    job_type: str
    attempts: int
    payload_json: dict[str, Any] = Field(default_factory=dict)


class JobExecutionOutcome(BaseModel):
    job_id: uuid.UUID
    job_type: str
    status: str
    attempts: int
    latency_ms: int
    result_json: dict[str, Any] | None = None
    error_code: str | None = None


JobHandler = Callable[[ClaimedJob], Awaitable[dict[str, Any]]]


class PostgresJobQueue:
    """Zero-Redis async job queue built on PostgreSQL `ingest_jobs` + `SKIP LOCKED`.

    Security Note:
    - Enqueuing & job execution run strictly inside RLS-enforced `tenant_session(user_id)`.
    - Multi-tenant claiming uses `admin_session` solely to atomically pick `(id, user_id)` with
      `FOR UPDATE SKIP LOCKED` and transition `queued -> processing`.
    - Payloads MUST contain only sanitized metadata/parameters (NEVER raw email PII).
    """

    def __init__(self, db: DatabaseManager | None = None) -> None:
        self._db = db or get_db_manager()

    async def enqueue(
        self,
        *,
        user_id: uuid.UUID,
        channel: str = "system",
        job_type: str = "ghost_subscription_hunt",
        payload_json: dict[str, Any] | None = None,
        scheduled_for: datetime | None = None,
    ) -> uuid.UUID:
        """Enqueue a job inside the tenant's RLS-enforced session."""
        async with self._db.tenant_session(user_id) as session:
            job = IngestJob(
                user_id=user_id,
                channel=channel[:32],
                job_type=job_type[:48],
                status="queued",
                attempts=0,
                payload_json=dict(payload_json or {}),
                scheduled_for=scheduled_for,
            )
            session.add(job)
            await session.flush()
            return job.id

    async def claim_next_job(self, *, max_attempts: int = 3) -> ClaimedJob | None:
        """Atomically claim one ready queued job using `FOR UPDATE SKIP LOCKED`."""
        async with self._db.admin_session() as session:
            row = (
                await session.execute(
                    text(
                        "SELECT id, user_id, channel, job_type, attempts, payload_json "
                        "FROM ingest_jobs "
                        "WHERE status = 'queued' "
                        "  AND (scheduled_for IS NULL OR scheduled_for <= now()) "
                        "  AND attempts < :max_attempts "
                        "ORDER BY created_at ASC "
                        "FOR UPDATE SKIP LOCKED "
                        "LIMIT 1"
                    ),
                    {"max_attempts": max_attempts},
                )
            ).first()
            if row is None:
                return None

            job_id, user_id, channel, job_type, attempts, payload = row
            next_attempts = int(attempts) + 1
            await session.execute(
                text(
                    "UPDATE ingest_jobs "
                    "SET status = 'processing', attempts = :attempts "
                    "WHERE id = :job_id"
                ),
                {"attempts": next_attempts, "job_id": job_id},
            )
            return ClaimedJob(
                id=job_id if isinstance(job_id, uuid.UUID) else uuid.UUID(str(job_id)),
                user_id=user_id if isinstance(user_id, uuid.UUID) else uuid.UUID(str(user_id)),
                channel=str(channel),
                job_type=str(job_type),
                attempts=next_attempts,
                payload_json=dict(payload or {}),
            )

    async def mark_done(
        self,
        *,
        job_id: uuid.UUID,
        user_id: uuid.UUID,
        result_json: dict[str, Any] | None,
        latency_ms: int,
        estimated_cost_usd: Decimal = Decimal("0.000000"),
    ) -> None:
        async with self._db.tenant_session(user_id) as session:
            job = (
                await session.execute(select(IngestJob).where(IngestJob.id == job_id))
            ).scalar_one_or_none()
            if job is not None:
                job.status = "done"
                job.result_json = result_json
                job.latency_ms = latency_ms
                job.estimated_cost_usd = estimated_cost_usd
                job.error_code = None
                job.completed_at = datetime.now(UTC)

    async def mark_failed(
        self,
        *,
        job_id: uuid.UUID,
        user_id: uuid.UUID,
        error_code: str,
        attempts: int,
        max_attempts: int = 3,
        retry_delay_seconds: int = 30,
    ) -> str:
        """Requeue with backoff if retries remain, otherwise mark permanently failed."""
        should_retry = attempts < max_attempts
        new_status = "queued" if should_retry else "failed"
        async with self._db.tenant_session(user_id) as session:
            job = (
                await session.execute(select(IngestJob).where(IngestJob.id == job_id))
            ).scalar_one_or_none()
            if job is not None:
                job.status = new_status
                job.error_code = error_code[:64]
                if should_retry:
                    job.scheduled_for = datetime.now(UTC) + timedelta(seconds=retry_delay_seconds)
                else:
                    job.completed_at = datetime.now(UTC)
        return new_status

    async def process_one(
        self,
        handlers: dict[str, JobHandler],
        *,
        max_attempts: int = 3,
    ) -> JobExecutionOutcome | None:
        """Claim and execute a single queued job, updating status & telemetry."""
        claimed = await self.claim_next_job(max_attempts=max_attempts)
        if claimed is None:
            return None

        handler = handlers.get(claimed.job_type)
        start = time.perf_counter()
        if handler is None:
            status = await self.mark_failed(
                job_id=claimed.id,
                user_id=claimed.user_id,
                error_code=f"unknown_job_type:{claimed.job_type}",
                attempts=claimed.attempts,
                max_attempts=1,
            )
            return JobExecutionOutcome(
                job_id=claimed.id,
                job_type=claimed.job_type,
                status=status,
                attempts=claimed.attempts,
                latency_ms=int((time.perf_counter() - start) * 1000),
                error_code=f"unknown_job_type:{claimed.job_type}",
            )

        try:
            result = await handler(claimed)
            latency_ms = int((time.perf_counter() - start) * 1000)
            await self.mark_done(
                job_id=claimed.id,
                user_id=claimed.user_id,
                result_json=result,
                latency_ms=latency_ms,
            )
            return JobExecutionOutcome(
                job_id=claimed.id,
                job_type=claimed.job_type,
                status="done",
                attempts=claimed.attempts,
                latency_ms=latency_ms,
                result_json=result,
            )
        except Exception as exc:
            latency_ms = int((time.perf_counter() - start) * 1000)
            err_code = type(exc).__name__
            status = await self.mark_failed(
                job_id=claimed.id,
                user_id=claimed.user_id,
                error_code=err_code,
                attempts=claimed.attempts,
                max_attempts=max_attempts,
            )
            return JobExecutionOutcome(
                job_id=claimed.id,
                job_type=claimed.job_type,
                status=status,
                attempts=claimed.attempts,
                latency_ms=latency_ms,
                error_code=err_code,
            )
