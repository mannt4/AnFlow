"""Pillars 2 & 3: Entity Resolution, Multi-Currency Dedup & Active-Learning Memory."""

from __future__ import annotations

from typing import Any

__all__ = [
    "ActiveLearningCategorizer",
    "CategorizationTier",
    "ClassificationResult",
    "EntityResolutionDecision",
    "EntityResolutionEngine",
    "HITLFeedbackResult",
    "LLMCategoryPrediction",
    "ResolutionAction",
    "ResolutionCandidate",
    "ResolutionOutcome",
    "RuleSuggestion",
    "normalize_merchant_key",
]

_MEMORY_EXPORTS = frozenset(
    {
        "ActiveLearningCategorizer",
        "CategorizationTier",
        "ClassificationResult",
        "HITLFeedbackResult",
        "LLMCategoryPrediction",
        "RuleSuggestion",
        "normalize_merchant_key",
    }
)
_RESOLUTION_EXPORTS = frozenset(
    {
        "EntityResolutionDecision",
        "EntityResolutionEngine",
        "ResolutionAction",
        "ResolutionCandidate",
        "ResolutionOutcome",
    }
)


def __getattr__(name: str) -> Any:
    if name in _MEMORY_EXPORTS:
        from app.intelligence import memory

        return getattr(memory, name)
    if name in _RESOLUTION_EXPORTS:
        from app.intelligence import resolution

        return getattr(resolution, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
