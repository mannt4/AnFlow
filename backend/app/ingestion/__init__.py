"""Pillar 1: Self-Healing Declarative Template Engine & Unified Multimodal Extraction."""

from app.ingestion.dom_fingerprint import (
    compute_dom_structure_hash,
    compute_plain_text_structure_hash,
    extract_sender_domain,
)
from app.ingestion.multimodal import MultimodalExtractor
from app.ingestion.schemas import (
    ExtractedTransactionBatch,
    ExtractedTransactionItem,
    ExtractionTelemetry,
    FieldSelectorSpec,
    IngestResult,
    SourceChannel,
    TemplateSpec,
    TxType,
)
from app.ingestion.service import IngestionService
from app.ingestion.template_engine import TemplateExecutionError, execute_template
from app.ingestion.template_lifecycle import TemplateLifecycleManager, batches_agree
from app.ingestion.template_synthesizer import TemplateSynthesizer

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
