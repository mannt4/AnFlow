"""Unit tests for the provider-agnostic LiteLLM Gateway, failover, BYOK, and Langfuse no-op."""

from __future__ import annotations

import math

import pytest
from pydantic import BaseModel

from app.core.config import Settings
from app.llm import BYOKConfig, LLMGateway, MockLLMProvider, ModelTier


class _SamplePayload(BaseModel):
    merchant: str
    amount: int


@pytest.mark.asyncio
async def test_gateway_failover_from_primary_to_fallback_model() -> None:
    """When primary Gemini model returns 429/5xx, gateway fails over cleanly to fallback model."""
    settings = Settings(
        llm_mode="mock",
        llm_tier1_model="gemini/gemini-2.5-flash",
        llm_fallback_tier1_model="openai/gpt-4o-mini",
        llm_max_retries=1,
        langfuse_public_key="",
        langfuse_secret_key="",
    )
    mock = MockLLMProvider()
    # Exhaust primary retries (2 attempts) with simulated 429 errors, then succeed on fallback
    mock.enqueue_response(RuntimeError("429 RateLimitError"))
    mock.enqueue_response(RuntimeError("503 ServiceUnavailable"))
    mock.enqueue_response({"merchant": "LAWSON", "amount": 540})

    gateway = LLMGateway(settings=settings, provider=mock)
    parsed, res = await gateway.complete_structured(
        messages=[{"role": "user", "content": "parse"}],
        response_model=_SamplePayload,
        tier=ModelTier.TIER_1_MULTIMODAL,
    )
    assert parsed.merchant == "LAWSON"
    assert parsed.amount == 540
    assert res.used_fallback is True
    assert "gpt-4o-mini" in res.model
    # Tracer recorded error spans + successful fallback span without Langfuse keys
    assert gateway.tracer.enabled is False
    assert len(gateway.tracer.local_spans) == 3
    assert gateway.tracer.local_spans[-1].status == "ok"
    assert gateway.tracer.local_spans[-1].used_fallback is True


@pytest.mark.asyncio
async def test_gateway_structured_schema_repair_retry_and_fence_stripping() -> None:
    """Invalid JSON on first try triggers a bounded repair retry and strips markdown fences."""
    settings = Settings(llm_mode="mock", llm_max_retries=0)
    mock = MockLLMProvider()
    mock.enqueue_response("not valid json at all")
    mock.enqueue_response('```json\n{"merchant": "HIGHLANDS COFFEE", "amount": 55000}\n```')

    gateway = LLMGateway(settings=settings, provider=mock)
    parsed, _ = await gateway.complete_structured(
        messages=[{"role": "user", "content": "extract"}],
        response_model=_SamplePayload,
        tier=ModelTier.TIER_2_REASONING,
    )
    assert parsed.merchant == "HIGHLANDS COFFEE"
    assert parsed.amount == 55000
    assert mock.call_count == 2


@pytest.mark.asyncio
async def test_gateway_byok_ollama_override_and_multilingual_embeddings() -> None:
    """Verify BYOK/Ollama routing override and deterministic 768-dim L2-normalized embeddings."""
    settings = Settings(llm_mode="mock")
    mock = MockLLMProvider()
    mock.enqueue_response({"merchant": "7-ELEVEN", "amount": 320})

    gateway = LLMGateway(settings=settings, provider=mock)
    byok = BYOKConfig(
        provider="ollama",
        model_override="ollama/qwen2.5:14b",
        api_base="http://localhost:11434",
    )
    parsed, res = await gateway.complete_structured(
        messages=[{"role": "user", "content": "test"}],
        response_model=_SamplePayload,
        tier=ModelTier.TIER_1_MULTIMODAL,
        byok=byok,
    )
    assert parsed.merchant == "7-ELEVEN"
    assert "ollama/qwen2.5:14b" in res.model

    emb = await gateway.embed(["Phở Thìn", "ラーメン一蘭", "Starbucks Coffee"], dimensions=768)
    assert emb.dimensions == 768
    assert len(emb.embeddings) == 3
    for vec in emb.embeddings:
        assert len(vec) == 768
        norm = math.sqrt(sum(x * x for x in vec))
        assert abs(norm - 1.0) < 1e-4
