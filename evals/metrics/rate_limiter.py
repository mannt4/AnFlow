"""Free-tier-friendly rate-limited LLM provider wrapper for live Gemini eval benchmarks."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from decimal import Decimal
from typing import Any

from app.llm.types import EmbeddingResult, LLMCompletionResult, LLMProviderProtocol, ModelTier

logger = logging.getLogger(__name__)

_RETRY_DELAY_RE = re.compile(r"retry\s+(?:in|after)\s+(\d+(?:\.\d+)?)\s*s", re.IGNORECASE)


class RateLimitedLLMProvider:
    """Wraps any `LLMProviderProtocol` with RPM pacing and 429 retry-after backoff."""

    def __init__(
        self,
        inner: LLMProviderProtocol,
        *,
        requests_per_minute: float = 8.0,
        max_rate_limit_retries: int = 4,
    ) -> None:
        self._inner = inner
        self._min_interval = 60.0 / max(1.0, requests_per_minute)
        self._max_rl_retries = max_rate_limit_retries
        self._last_call_ts: float = 0.0
        self._lock = asyncio.Lock()

        # Telemetry counters
        self.total_calls: int = 0
        self.embed_calls: int = 0
        self.rate_limit_retries: int = 0
        self.total_prompt_tokens: int = 0
        self.total_completion_tokens: int = 0
        self.total_cost_usd: Decimal = Decimal("0.000000")
        self.latencies_ms: list[float] = []

    async def _pace(self) -> None:
        async with self._lock:
            now = time.monotonic()
            wait = self._min_interval - (now - self._last_call_ts)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_call_ts = time.monotonic()

    @staticmethod
    def _is_retryable_error(exc: Exception) -> bool:
        msg = f"{type(exc).__name__}: {exc}".lower()
        return any(
            tok in msg
            for tok in (
                "429",
                "rate limit",
                "ratelimit",
                "resource_exhausted",
                "quota",
                "too many",
                "503",
                "serviceunavailable",
                "overloaded",
                "timeout",
                "temporarily unavailable",
            )
        )

    @staticmethod
    def _extract_retry_seconds(exc: Exception, attempt: int) -> float:
        m = _RETRY_DELAY_RE.search(str(exc))
        if m:
            return min(65.0, max(4.0, float(m.group(1)) + 1.5))
        return min(45.0, 4.0 * (2**attempt))

    async def complete(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tier: ModelTier,
        response_schema: dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        temperature: float = 0.0,
        request_timeout_seconds: int = 45,
        api_key: str | None = None,
        api_base: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> LLMCompletionResult:
        last_exc: Exception | None = None
        for attempt in range(self._max_rl_retries + 1):
            await self._pace()
            try:
                res = await self._inner.complete(
                    model=model,
                    messages=messages,
                    tier=tier,
                    response_schema=response_schema,
                    tools=tools,
                    tool_choice=tool_choice,
                    temperature=temperature,
                    request_timeout_seconds=request_timeout_seconds,
                    api_key=api_key,
                    api_base=api_base,
                    metadata=metadata,
                )
                self.total_calls += 1
                self.total_prompt_tokens += res.usage.prompt_tokens
                self.total_completion_tokens += res.usage.completion_tokens
                self.total_cost_usd += res.usage.estimated_cost_usd
                self.latencies_ms.append(float(res.latency_ms))
                return res
            except Exception as exc:
                last_exc = exc
                if self._is_retryable_error(exc) and attempt < self._max_rl_retries:
                    delay = self._extract_retry_seconds(exc, attempt)
                    self.rate_limit_retries += 1
                    logger.warning(
                        "Live LLM transient error (%s, attempt %d/%d); sleeping %.1fs",
                        type(exc).__name__,
                        attempt + 1,
                        self._max_rl_retries,
                        delay,
                    )
                    await asyncio.sleep(delay)
                    continue
                raise
        assert last_exc is not None
        raise last_exc

    async def embed(
        self,
        *,
        model: str,
        texts: list[str],
        dimensions: int = 768,
        request_timeout_seconds: int = 45,
        api_key: str | None = None,
        api_base: str | None = None,
    ) -> EmbeddingResult:
        last_exc: Exception | None = None
        for attempt in range(self._max_rl_retries + 1):
            await self._pace()
            try:
                res = await self._inner.embed(
                    model=model,
                    texts=texts,
                    dimensions=dimensions,
                    request_timeout_seconds=request_timeout_seconds,
                    api_key=api_key,
                    api_base=api_base,
                )
                self.embed_calls += 1
                self.total_cost_usd += res.estimated_cost_usd
                return res
            except Exception as exc:
                last_exc = exc
                if self._is_retryable_error(exc) and attempt < self._max_rl_retries:
                    delay = self._extract_retry_seconds(exc, attempt)
                    self.rate_limit_retries += 1
                    logger.warning(
                        "Live Embedding transient error (%s, attempt %d/%d); sleeping %.1fs",
                        type(exc).__name__,
                        attempt + 1,
                        self._max_rl_retries,
                        delay,
                    )
                    await asyncio.sleep(delay)
                    continue
                raise
        assert last_exc is not None
        raise last_exc
