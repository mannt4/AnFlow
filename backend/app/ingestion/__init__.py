"""Pillar 1: Self-Healing Declarative Template Engine & Unified Multimodal Extraction."""

from __future__ import annotations

from typing import Any

__all__ = [
    "ExtractedTransactionBatch",
    "ExtractedTransactionItem",
    "ExtractionTelemetry",
    "FieldSelectorSpec",
    "IngestResult",
    "IngestionService",
    "MultimodalExtractor",
    "SourceChannel",
    "TemplateExecutionError",
    "TemplateLifecycleManager",
    "TemplateSpec",
    "TemplateSynthesizer",
    "TxType",
    "batches_agree",
    "compute_dom_structure_hash",
    "compute_plain_text_structure_hash",
    "execute_template",
    "extract_sender_domain",
]

_LAZY_MAP: dict[str, tuple[str, str]] = {
    "compute_dom_structure_hash": ("app.ingestion.dom_fingerprint", "compute_dom_structure_hash"),
    "compute_plain_text_structure_hash": (
        "app.ingestion.dom_fingerprint",
        "compute_plain_text_structure_hash",
    ),
    "extract_sender_domain": ("app.ingestion.dom_fingerprint", "extract_sender_domain"),
    "MultimodalExtractor": ("app.ingestion.multimodal", "MultimodalExtractor"),
    "ExtractedTransactionBatch": ("app.ingestion.schemas", "ExtractedTransactionBatch"),
    "ExtractedTransactionItem": ("app.ingestion.schemas", "ExtractedTransactionItem"),
    "ExtractionTelemetry": ("app.ingestion.schemas", "ExtractionTelemetry"),
    "FieldSelectorSpec": ("app.ingestion.schemas", "FieldSelectorSpec"),
    "IngestResult": ("app.ingestion.schemas", "IngestResult"),
    "SourceChannel": ("app.ingestion.schemas", "SourceChannel"),
    "TemplateSpec": ("app.ingestion.schemas", "TemplateSpec"),
    "TxType": ("app.ingestion.schemas", "TxType"),
    "IngestionService": ("app.ingestion.service", "IngestionService"),
    "TemplateExecutionError": ("app.ingestion.template_engine", "TemplateExecutionError"),
    "execute_template": ("app.ingestion.template_engine", "execute_template"),
    "TemplateLifecycleManager": ("app.ingestion.template_lifecycle", "TemplateLifecycleManager"),
    "batches_agree": ("app.ingestion.template_lifecycle", "batches_agree"),
    "TemplateSynthesizer": ("app.ingestion.template_synthesizer", "TemplateSynthesizer"),
}


def __getattr__(name: str) -> Any:
    target = _LAZY_MAP.get(name)
    if target is not None:
        import importlib

        mod = importlib.import_module(target[0])
        return getattr(mod, target[1])
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
