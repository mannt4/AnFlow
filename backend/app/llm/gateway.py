"""Provider-agnostic LLM Gateway powered by LiteLLM.

Supports:
- Tier 1 Multimodal (Gemini 2.5 Flash) + automatic failover (OpenAI gpt-4o-mini)
- Tier 2 Deep Reasoning (Gemini 2.5 Pro / Claude Sonnet) + failover (OpenAI gpt-4o)
- Multilingual Embeddings (gemini-embedding-001, 768-dim)
- Optional BYOK / self-hosted Ollama overrides per call
- PII-redacted Langfuse observability hooks (graceful no-op when unset)
- Deterministic offline ($0) `MockLLMProvider` for tests & local development
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import time
from decimal import Decimal
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from app.core.config import Settings, get_settings
from app.llm.langfuse_hook import ObservabilityTracer
from app.llm.mock_provider import MockLLMProvider
from app.llm.types import (
    BYOKConfig,
    EmbeddingResult,
    LLMCompletionResult,
    LLMProviderProtocol,
    LLMUsage,
    ModelTier,
    ToolCall,
)

logger = logging.getLogger(__name__)

TModel = TypeVar("TModel", bound=BaseModel)

_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)

# Approximate fallback cost table (USD per 1M tokens) when LiteLLM pricing lookup is unavailable
_FALLBACK_PRICE_PER_1M: dict[str, tuple[Decimal, Decimal]] = {
    "gemini-3.5-flash-lite": (Decimal("0.10"), Decimal("0.40")),
    "gemini-3.5-flash": (Decimal("0.15"), Decimal("0.60")),
    "gemini-3": (Decimal("0.15"), Decimal("0.60")),
    "gemini-2.5-flash": (Decimal("0.15"), Decimal("0.60")),
    "gemini-2.5-pro": (Decimal("1.25"), Decimal("5.00")),
    "gpt-4o-mini": (Decimal("0.15"), Decimal("0.60")),
    "gpt-4o": (Decimal("2.50"), Decimal("10.00")),
    "claude-sonnet": (Decimal("3.00"), Decimal("15.00")),
}


class LLMGatewayError(RuntimeError):
    """Raised when primary and fallback LLM providers both fail or return invalid output."""


class LiteLLMProvider:
    """Live provider delegating to `litellm.acompletion` and `litellm.aembedding`."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def _resolve_api_key(self, model: str, explicit_key: str | None) -> str | None:
        if explicit_key:
            return explicit_key
        lower = model.lower()
        if lower.startswith(("gemini/", "vertex_ai/")):
            return self._settings.gemini_api_key
        if lower.startswith(("openai/", "gpt-")):
            return self._settings.openai_api_key
        if lower.startswith(("anthropic/", "claude-")):
            return self._settings.anthropic_api_key
        return None

    def _resolve_api_base(self, model: str, explicit_base: str | None) -> str | None:
        if explicit_base:
            return explicit_base
        if model.lower().startswith("ollama/") and self._settings.ollama_api_base:
            return self._settings.ollama_api_base
        return None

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
        import litellm

        start = time.perf_counter()
        effective_messages = [dict(m) for m in messages]
        if response_schema is not None:
            schema_note = (
                "\n\nReturn ONLY a single valid JSON object matching this exact JSON Schema:\n"
                f"{json.dumps(response_schema, ensure_ascii=False)}"
            )
            if effective_messages and effective_messages[0].get("role") == "system":
                effective_messages[0]["content"] = (
                    str(effective_messages[0].get("content") or "") + schema_note
                )
            else:
                effective_messages.insert(
                    0,
                    {"role": "system", "content": schema_note.strip()},
                )

        kwargs: dict[str, Any] = {
            "model": model,
            "messages": effective_messages,
            "temperature": temperature,
            "timeout": request_timeout_seconds,
            "drop_params": True,
        }
        resolved_key = self._resolve_api_key(model, api_key)
        resolved_base = self._resolve_api_base(model, api_base)
        if resolved_key:
            kwargs["api_key"] = resolved_key
        if resolved_base:
            kwargs["api_base"] = resolved_base
        if response_schema is not None:
            kwargs["response_format"] = {"type": "json_object"}
        elif tools:
            kwargs["tools"] = tools
            if tool_choice is not None:
                kwargs["tool_choice"] = tool_choice

        raw = await litellm.acompletion(**kwargs)
        latency_ms = int((time.perf_counter() - start) * 1000)

        choice0 = raw.choices[0]
        msg_obj = choice0.message
        content = str(getattr(msg_obj, "content", None) or "")
        raw_tcs = getattr(msg_obj, "tool_calls", None) or []
        parsed_tcs: list[ToolCall] = []
        for idx, tc in enumerate(raw_tcs):
            fn = getattr(tc, "function", None)
            if fn is None and isinstance(tc, dict):
                fn = tc.get("function") or {}
            tc_id = str(
                getattr(tc, "id", None)
                or (tc.get("id") if isinstance(tc, dict) else None)
                or f"call_{idx}"
            )
            fn_name = str(
                getattr(fn, "name", None) or (fn.get("name") if isinstance(fn, dict) else "")
            )
            fn_args = (
                getattr(fn, "arguments", None) if not isinstance(fn, dict) else fn.get("arguments")
            )
            if isinstance(fn_args, dict):
                args_str = json.dumps(fn_args, ensure_ascii=False)
            else:
                args_str = str(fn_args or "{}")
            if fn_name:
                parsed_tcs.append(ToolCall(id=tc_id, name=fn_name, arguments_json=args_str))

        raw_finish = getattr(choice0, "finish_reason", None)
        finish_reason = str(raw_finish).lower() if raw_finish is not None else None
        usage_obj = getattr(raw, "usage", None)
        prompt_tokens = int(getattr(usage_obj, "prompt_tokens", 0) or 0)
        completion_tokens = int(getattr(usage_obj, "completion_tokens", 0) or 0)
        total_tokens = int(
            getattr(usage_obj, "total_tokens", prompt_tokens + completion_tokens) or 0
        )

        cost = _estimate_cost(raw, model, prompt_tokens, completion_tokens)
        return LLMCompletionResult(
            content=content,
            model=model,
            tier=tier,
            latency_ms=latency_ms,
            usage=LLMUsage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                estimated_cost_usd=cost,
            ),
            finish_reason=finish_reason,
            tool_calls=parsed_tcs,
        )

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
        import litellm

        start = time.perf_counter()
        kwargs: dict[str, Any] = {
            "model": model,
            "input": texts,
            "timeout": request_timeout_seconds,
        }
        if dimensions:
            kwargs["dimensions"] = dimensions
        resolved_key = self._resolve_api_key(model, api_key)
        resolved_base = self._resolve_api_base(model, api_base)
        if resolved_key:
            kwargs["api_key"] = resolved_key
        if resolved_base:
            kwargs["api_base"] = resolved_base

        raw = await litellm.aembedding(**kwargs)
        latency_ms = int((time.perf_counter() - start) * 1000)
        embeddings = [list(item["embedding"]) for item in raw.data]
        return EmbeddingResult(
            embeddings=embeddings,
            model=model,
            dimensions=len(embeddings[0]) if embeddings else dimensions,
            latency_ms=latency_ms,
            estimated_cost_usd=Decimal("0.000010"),
        )


def _estimate_cost(
    raw_response: Any, model: str, prompt_tokens: int, completion_tokens: int
) -> Decimal:
    try:
        import litellm

        computed = litellm.completion_cost(completion_response=raw_response)
        if computed is not None:
            return Decimal(str(computed)).quantize(Decimal("0.000001"))
    except Exception as exc:
        logger.debug("LiteLLM cost lookup fallback for %s: %s", model, type(exc).__name__)

    lower = model.lower()
    for key, (in_rate, out_rate) in _FALLBACK_PRICE_PER_1M.items():
        if key in lower:
            cost = (
                Decimal(prompt_tokens) * in_rate + Decimal(completion_tokens) * out_rate
            ) / Decimal("1000000")
            return cost.quantize(Decimal("0.000001"))
    return Decimal("0.000000")


def _strip_json_fences(raw_text: str) -> str:
    cleaned = raw_text.strip()
    cleaned = _CODE_FENCE_RE.sub("", cleaned).strip()
    return cleaned


class LLMGateway:
    """Provider-agnostic LLM gateway with failover, structured validation, and observability."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        provider: LLMProviderProtocol | None = None,
        tracer: ObservabilityTracer | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._tracer = tracer or ObservabilityTracer(self._settings)
        if provider is not None:
            self._provider = provider
        elif self._settings.llm_mode == "mock":
            self._provider = MockLLMProvider()
        else:
            self._provider = LiteLLMProvider(self._settings)

    @property
    def provider(self) -> LLMProviderProtocol:
        return self._provider

    @property
    def tracer(self) -> ObservabilityTracer:
        return self._tracer

    def _model_chain_for_tier(
        self,
        tier: ModelTier,
        byok: BYOKConfig | None,
        model_override: str | None = None,
    ) -> list[str]:
        if byok and byok.model_override:
            return [byok.model_override]
        if tier == ModelTier.TIER_1_MULTIMODAL:
            chain = [
                self._settings.llm_tier1_model,
                self._settings.llm_fallback_tier1_model,
            ]
        elif tier == ModelTier.TIER_2_REASONING:
            chain = [
                self._settings.llm_tier2_model,
                self._settings.llm_fallback_tier2_model,
            ]
        else:
            chain = [self._settings.llm_embedding_model]
        if model_override and model_override.strip():
            clean_ov = model_override.strip()
            return list(dict.fromkeys([clean_ov, *chain]))
        return chain

    async def complete(
        self,
        *,
        messages: list[dict[str, Any]],
        tier: ModelTier = ModelTier.TIER_1_MULTIMODAL,
        response_schema: dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        temperature: float = 0.0,
        byok: BYOKConfig | None = None,
        model_override: str | None = None,
        span_name: str = "llm_completion",
        metadata: dict[str, Any] | None = None,
    ) -> LLMCompletionResult:
        """Execute an LLM completion with bounded exponential-backoff retry and model failover."""
        models = self._model_chain_for_tier(tier, byok, model_override=model_override)
        trace_id = self._tracer.new_trace_id()
        last_error: Exception | None = None

        for model_idx, model in enumerate(models):
            used_fallback = model_idx > 0
            max_attempts = max(1, self._settings.llm_max_retries + 1)

            for attempt in range(max_attempts):
                start = time.perf_counter()
                try:
                    result = await self._provider.complete(
                        model=model,
                        messages=messages,
                        tier=tier,
                        response_schema=response_schema,
                        tools=tools,
                        tool_choice=tool_choice,
                        temperature=temperature,
                        request_timeout_seconds=self._settings.llm_request_timeout_seconds,
                        api_key=byok.api_key if byok else None,
                        api_base=byok.api_base if byok else None,
                        metadata=metadata,
                    )
                    result.trace_id = trace_id
                    result.used_fallback = used_fallback
                    self._tracer.record_generation(
                        trace_id=trace_id,
                        span_name=span_name,
                        model=result.model,
                        tier=tier.value,
                        latency_ms=result.latency_ms,
                        prompt_tokens=result.usage.prompt_tokens,
                        completion_tokens=result.usage.completion_tokens,
                        estimated_cost_usd=result.usage.estimated_cost_usd,
                        used_fallback=used_fallback,
                        metadata=metadata,
                    )
                    return result
                except Exception as exc:
                    last_error = exc
                    elapsed_ms = int((time.perf_counter() - start) * 1000)
                    logger.warning(
                        "LLM call failed (model=%s, attempt=%d/%d, error=%s)",
                        model,
                        attempt + 1,
                        max_attempts,
                        type(exc).__name__,
                    )
                    self._tracer.record_generation(
                        trace_id=trace_id,
                        span_name=span_name,
                        model=model,
                        tier=tier.value,
                        latency_ms=elapsed_ms,
                        used_fallback=used_fallback,
                        status="error",
                        error_type=type(exc).__name__,
                        metadata=metadata,
                    )
                    if attempt + 1 < max_attempts:
                        backoff = (
                            min(0.05 * (2**attempt), 1.0)
                            if self._settings.llm_mode == "mock"
                            else min(0.5 * (2**attempt), 4.0)
                        )
                        await asyncio.sleep(backoff)

        err_name = type(last_error).__name__ if last_error else "unknown"
        raise LLMGatewayError(
            f"All models failed for tier={tier.value}: {err_name}"
        ) from last_error

    async def complete_structured(
        self,
        *,
        messages: list[dict[str, Any]],
        response_model: type[TModel],
        tier: ModelTier = ModelTier.TIER_1_MULTIMODAL,
        temperature: float = 0.0,
        byok: BYOKConfig | None = None,
        model_override: str | None = None,
        span_name: str = "llm_structured",
        metadata: dict[str, Any] | None = None,
    ) -> tuple[TModel, LLMCompletionResult]:
        """Run completion and validate strictly against a Pydantic v2 `response_model`."""
        schema = response_model.model_json_schema()
        result = await self.complete(
            messages=messages,
            tier=tier,
            response_schema=schema,
            temperature=temperature,
            byok=byok,
            model_override=model_override,
            span_name=span_name,
            metadata=metadata,
        )

        cleaned = _strip_json_fences(result.content)
        try:
            parsed = response_model.model_validate_json(cleaned)
            return parsed, result
        except (ValidationError, json.JSONDecodeError) as first_err:
            # One bounded schema-repair retry
            repair_messages = [
                *messages,
                {"role": "assistant", "content": result.content},
                {
                    "role": "user",
                    "content": (
                        "Your previous JSON failed strict schema validation. "
                        f"Error: {first_err}. Return ONLY valid JSON matching the schema."
                    ),
                },
            ]
            repaired = await self.complete(
                messages=repair_messages,
                tier=tier,
                response_schema=schema,
                temperature=0.0,
                byok=byok,
                model_override=model_override,
                span_name=f"{span_name}_repair",
                metadata=metadata,
            )
            try:
                parsed = response_model.model_validate_json(_strip_json_fences(repaired.content))
                return parsed, repaired
            except (ValidationError, json.JSONDecodeError) as second_err:
                raise LLMGatewayError(
                    f"Structured output failed Pydantic validation for "
                    f"{response_model.__name__}: {second_err}"
                ) from second_err

    async def embed(
        self,
        texts: list[str],
        *,
        dimensions: int = 768,
        byok: BYOKConfig | None = None,
    ) -> EmbeddingResult:
        """Generate multilingual embeddings (`gemini-embedding-001`, 768-dim)."""
        model = (
            byok.model_override
            if byok and byok.model_override
            else self._settings.llm_embedding_model
        )
        trace_id = self._tracer.new_trace_id()
        res = await self._provider.embed(
            model=model,
            texts=texts,
            dimensions=dimensions,
            request_timeout_seconds=self._settings.llm_request_timeout_seconds,
            api_key=byok.api_key if byok else None,
            api_base=byok.api_base if byok else None,
        )
        res.trace_id = trace_id
        self._tracer.record_generation(
            trace_id=trace_id,
            span_name="llm_embedding",
            model=res.model,
            tier=ModelTier.EMBEDDING.value,
            latency_ms=res.latency_ms,
            estimated_cost_usd=res.estimated_cost_usd,
            metadata={"batch_size": len(texts), "dimensions": res.dimensions},
        )
        return res

    @staticmethod
    def build_image_block(image_bytes: bytes, mime_type: str = "image/png") -> dict[str, Any]:
        """Encode image bytes as a LiteLLM multimodal image block using true magic-byte MIME."""
        from app.ingestion.media_utils import normalize_image_for_vision

        norm_bytes, true_mime = normalize_image_for_vision(image_bytes, declared_mime=mime_type)
        encoded = base64.b64encode(norm_bytes).decode("ascii")
        return {
            "type": "image_url",
            "image_url": {"url": f"data:{true_mime};base64,{encoded}"},
        }

    @staticmethod
    def build_audio_block(audio_bytes: bytes, audio_format: str = "wav") -> dict[str, Any]:
        """Encode audio bytes for native Gemini Flash multimodal audio via LiteLLM."""
        encoded = base64.b64encode(audio_bytes).decode("ascii")
        return {
            "type": "input_audio",
            "input_audio": {"data": encoded, "format": audio_format},
        }

    @staticmethod
    def build_pdf_block(pdf_bytes: bytes) -> dict[str, Any]:
        """Encode PDF bytes for native multimodal PDF extraction via LiteLLM."""
        encoded = base64.b64encode(pdf_bytes).decode("ascii")
        return {
            "type": "file",
            "file": {"file_data": f"data:application/pdf;base64,{encoded}"},
        }


_default_gateway: LLMGateway | None = None


def get_llm_gateway() -> LLMGateway:
    """Return process-wide LLMGateway singleton."""
    global _default_gateway
    if _default_gateway is None:
        _default_gateway = LLMGateway()
    return _default_gateway


def reset_llm_gateway() -> None:
    """Reset singleton gateway (for tests)."""
    global _default_gateway
    _default_gateway = None
