"""Core data types and protocols for the AnFlow LLM Gateway."""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from typing import Any, Protocol

from pydantic import BaseModel, Field


class ModelTier(StrEnum):
    """Cost-ordered model routing tiers (docs/ARCHITECTURE.md Section 4)."""

    TIER_1_MULTIMODAL = "tier_1_multimodal"
    TIER_2_REASONING = "tier_2_reasoning"
    EMBEDDING = "embedding"


class BYOKConfig(BaseModel):
    """Optional Bring-Your-Own-Key or self-hosted Ollama per-request override."""

    provider: str | None = None
    model_override: str | None = None
    api_key: str | None = None
    api_base: str | None = None


class LLMUsage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    estimated_cost_usd: Decimal = Field(default=Decimal("0.000000"))


class LLMCompletionResult(BaseModel):
    content: str
    model: str
    tier: ModelTier
    latency_ms: int = 0
    usage: LLMUsage = Field(default_factory=LLMUsage)
    trace_id: str = ""
    used_fallback: bool = False


class EmbeddingResult(BaseModel):
    embeddings: list[list[float]]
    model: str
    dimensions: int = 768
    latency_ms: int = 0
    estimated_cost_usd: Decimal = Field(default=Decimal("0.000000"))
    trace_id: str = ""


class LLMProviderProtocol(Protocol):
    """Protocol implemented by both LiteLLM live provider and deterministic offline mock."""

    async def complete(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tier: ModelTier,
        response_schema: dict[str, Any] | None = None,
        temperature: float = 0.0,
        request_timeout_seconds: int = 45,
        api_key: str | None = None,
        api_base: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> LLMCompletionResult: ...

    async def embed(
        self,
        *,
        model: str,
        texts: list[str],
        dimensions: int = 768,
        request_timeout_seconds: int = 45,
        api_key: str | None = None,
        api_base: str | None = None,
    ) -> EmbeddingResult: ...
