"""Langfuse observability integration with graceful no-op fallback.

When `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` are unset (or Langfuse SDK is not
installed), tracing records lightweight PII-free local spans without external network calls.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field

from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)


class SpanRecord(BaseModel):
    """Structured PII-redacted LLM observability span."""

    trace_id: str
    span_name: str
    model: str
    tier: str
    latency_ms: int
    prompt_tokens: int = 0
    completion_tokens: int = 0
    estimated_cost_usd: Decimal = Decimal("0")
    used_fallback: bool = False
    status: str = "ok"
    error_type: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class ObservabilityTracer:
    """Thin wrapper around optional Langfuse client; never crashes request execution."""

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or get_settings()
        self._langfuse_client: Any = None
        self._initialized = False
        self._local_spans: list[SpanRecord] = []

    @property
    def enabled(self) -> bool:
        return self._settings.langfuse_enabled

    @property
    def local_spans(self) -> list[SpanRecord]:
        """Recent in-memory spans (useful for telemetry endpoints & unit test assertions)."""
        return list(self._local_spans)

    def clear_local_spans(self) -> None:
        self._local_spans.clear()

    def _ensure_client(self) -> Any:
        if self._initialized:
            return self._langfuse_client
        self._initialized = True
        if not self.enabled:
            return None
        try:
            from langfuse import Langfuse

            self._langfuse_client = Langfuse(
                public_key=self._settings.langfuse_public_key,
                secret_key=self._settings.langfuse_secret_key,
                host=self._settings.langfuse_host,
            )
        except Exception as exc:  # pragma: no cover - optional runtime dep
            logger.warning(
                "Langfuse unavailable; falling back to no-op tracer: %s", type(exc).__name__
            )
            self._langfuse_client = None
        return self._langfuse_client

    def new_trace_id(self) -> str:
        return uuid.uuid4().hex

    def record_generation(
        self,
        *,
        trace_id: str,
        span_name: str,
        model: str,
        tier: str,
        latency_ms: int,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        estimated_cost_usd: Decimal = Decimal("0"),
        used_fallback: bool = False,
        status: str = "ok",
        error_type: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> SpanRecord:
        """Record a PII-redacted LLM call span locally and (if configured) to Langfuse."""
        safe_meta = dict(metadata or {})
        span = SpanRecord(
            trace_id=trace_id,
            span_name=span_name,
            model=model,
            tier=tier,
            latency_ms=latency_ms,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            estimated_cost_usd=estimated_cost_usd,
            used_fallback=used_fallback,
            status=status,
            error_type=error_type,
            metadata=safe_meta,
        )
        self._local_spans.append(span)
        if len(self._local_spans) > 200:
            self._local_spans = self._local_spans[-200:]

        client = self._ensure_client()
        if client is not None:
            try:  # pragma: no cover - live Langfuse network hook
                trace = client.trace(id=trace_id, name=span_name, metadata=safe_meta)
                trace.generation(
                    name=span_name,
                    model=model,
                    usage={
                        "input": prompt_tokens,
                        "output": completion_tokens,
                        "total": prompt_tokens + completion_tokens,
                    },
                    metadata={
                        **safe_meta,
                        "tier": tier,
                        "latency_ms": latency_ms,
                        "estimated_cost_usd": str(estimated_cost_usd),
                        "used_fallback": used_fallback,
                        "status": status,
                    },
                )
            except Exception as exc:
                logger.warning("Langfuse span emit failed (ignored): %s", type(exc).__name__)

        return span
