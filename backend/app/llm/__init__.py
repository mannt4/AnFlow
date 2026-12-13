"""Provider-agnostic LLM Gateway powered by LiteLLM with offline test double support."""

from app.llm.gateway import LLMGateway, LLMGatewayError, get_llm_gateway
from app.llm.langfuse_hook import ObservabilityTracer, SpanRecord
from app.llm.mock_provider import MockLLMProvider
from app.llm.types import (
    BYOKConfig,
    EmbeddingResult,
    LLMCompletionResult,
    LLMUsage,
    ModelTier,
)

__all__ = [
    "BYOKConfig",
    "EmbeddingResult",
    "LLMCompletionResult",
    "LLMGateway",
    "LLMGatewayError",
    "LLMUsage",
    "MockLLMProvider",
    "ModelTier",
    "ObservabilityTracer",
    "SpanRecord",
    "get_llm_gateway",
]
