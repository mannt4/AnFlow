"""Strict Pydantic v2 schemas for Pillar 1 extraction & declarative template specs."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.privacy.models import GmailVerificationInfo

TxType = Literal["expense", "income", "transfer", "refund", "adjustment"]
SourceChannel = Literal[
    "email",
    "batch_screenshot",
    "receipt_photo",
    "voice",
    "quick_text",
    "csv_pdf",
    "reconciliation",
]
TemplateStatus = Literal["candidate", "shadow", "active", "degraded"]

_FORBIDDEN_XPATH_TOKENS: tuple[str, ...] = (
    "document(",
    "system-property(",
    "unparsed-entity",
    "function-available(",
    "element-available(",
    "ext:",
    "exsl:",
)


class ExtractedTransactionItem(BaseModel):
    """Single normalized financial transaction extracted from any channel."""

    tx_type: TxType = "expense"
    amount: Decimal = Field(gt=Decimal("0"))
    currency: str = Field(min_length=3, max_length=3)
    occurred_at: datetime
    merchant: str = Field(min_length=1, max_length=255)
    merchant_normalized: str | None = Field(default=None, max_length=255)
    account_hint: str | None = Field(default=None, max_length=120)
    category_hint: str | None = Field(default=None, max_length=64)
    category_hint_source: str | None = Field(default=None, max_length=64)
    confidence: float = Field(default=0.90, ge=0.0, le=1.0)
    note: str | None = Field(default=None, max_length=500)
    external_ref: str | None = Field(default=None, max_length=128)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("amount", mode="before")
    @classmethod
    def _coerce_decimal(cls, value: Any) -> Decimal:
        if isinstance(value, Decimal):
            return value
        if isinstance(value, bool):
            raise ValueError("amount cannot be boolean")
        if isinstance(value, (int, float)):
            return Decimal(str(value))
        if isinstance(value, str):
            cleaned = value.strip().replace(",", "")
            try:
                return Decimal(cleaned)
            except InvalidOperation as exc:
                raise ValueError(f"Invalid decimal amount: {value!r}") from exc
        raise ValueError(f"Unsupported amount type: {type(value).__name__}")

    @field_validator("amount")
    @classmethod
    def _validate_finite_amount(cls, value: Decimal) -> Decimal:
        if not value.is_finite() or value <= Decimal("0"):
            raise ValueError("amount must be a finite positive Decimal")
        return value.quantize(Decimal("0.0001"))

    @field_validator("currency", mode="before")
    @classmethod
    def _normalize_currency(cls, value: Any) -> str:
        raw = str(value or "").strip().upper()
        symbol_map = {
            "¥": "JPY",
            "￥": "JPY",
            "円": "JPY",
            "YEN": "JPY",
            "YÊN": "JPY",
            "₫": "VND",
            "Đ": "VND",
            "VNĐ": "VND",
            "$": "USD",
            "US$": "USD",
            "€": "EUR",
            "£": "GBP",
        }
        normalized = symbol_map.get(raw, raw)
        if len(normalized) != 3 or not normalized.isalpha():
            raise ValueError(f"currency must be a 3-letter ISO-4217 code, got {value!r}")
        return normalized

    @field_validator("occurred_at", mode="after")
    @classmethod
    def _ensure_tz_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    @field_validator("merchant", mode="before")
    @classmethod
    def _clean_merchant(cls, value: Any) -> str:
        cleaned = re.sub(r"\s+", " ", str(value or "")).strip()
        if not cleaned:
            raise ValueError("merchant must be non-empty")
        return cleaned[:255]


class ExtractedTransactionBatch(BaseModel):
    """Unified Pillar 1 extraction contract shared by email, vision, audio, text, and statements."""

    items: list[ExtractedTransactionItem] = Field(default_factory=list)
    source_channel: SourceChannel
    extraction_notes: str | None = None
    is_financial_document: bool = True


PageExtractionRoute = Literal[
    "clean_text_tabular",
    "clean_text_freeform",
    "visual_multimodal",
]
ReconciliationMode = Literal[
    "running_balance_chain",
    "period_total",
    "structural_sanity",
]
ReconciliationGate = Literal["green", "amber", "red"]
PrivacyMode = Literal["local_scrubbed_only", "visual_redacted_zdr"]


class PageHealthReport(BaseModel):
    """Local ($0) health diagnostic for a single PDF page before routing."""

    page_index: int = Field(ge=0)
    route: PageExtractionRoute
    text_char_count: int = Field(default=0, ge=0)
    cid_corruption_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    visual_coverage_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    column_geometry_score: float = Field(default=0.0, ge=0.0, le=1.0)
    reason: str = ""


class ReconciliationReport(BaseModel):
    """Deterministic Python `Decimal` accounting audit produced by `StatementVerifier` ($0)."""

    mode: ReconciliationMode = "structural_sanity"
    gate: ReconciliationGate = "green"
    auto_healed_pages: list[int] = Field(default_factory=list)
    checked_rows: int = Field(default=0, ge=0)
    mismatched_rows: int = Field(default=0, ge=0)
    opening_balance: Decimal | None = None
    ending_balance: Decimal | None = None
    expected_delta: Decimal | None = None
    actual_delta: Decimal | None = None
    discrepancy_amount: Decimal | None = None
    suspect_pages: list[int] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class ExtractedStatementRow(BaseModel):
    """Extended statement-page row emitted by visual/text PDF extraction with optional balance."""

    tx_type: TxType = "expense"
    amount: Decimal = Field(gt=Decimal("0"))
    currency: str = Field(min_length=3, max_length=3)
    occurred_at: datetime
    merchant: str = Field(min_length=1, max_length=255)
    merchant_normalized: str | None = Field(default=None, max_length=255)
    account_hint: str | None = Field(default=None, max_length=120)
    category_hint: str | None = Field(default=None, max_length=64)
    confidence: float = Field(default=0.90, ge=0.0, le=1.0)
    note: str | None = Field(default=None, max_length=500)
    running_balance: Decimal | None = None
    page_number: int | None = Field(default=None, ge=1)
    row_index_on_page: int | None = Field(default=None, ge=0)

    @field_validator("amount", "running_balance", mode="before")
    @classmethod
    def _coerce_row_decimal(cls, value: Any) -> Decimal | None:
        if value is None or value == "" or isinstance(value, bool):
            return None
        if isinstance(value, Decimal):
            return value if value.is_finite() else None
        if isinstance(value, (int, float)):
            d = Decimal(str(value))
            return d if d.is_finite() else None
        if isinstance(value, str):
            cleaned = re.sub(r"[^\d,.\-+]", "", value.strip()).replace(",", "")
            if not cleaned or cleaned in ("+", "-", "."):
                return None
            try:
                d = Decimal(cleaned)
                return d if d.is_finite() else None
            except InvalidOperation:
                return None
        return None

    @field_validator("amount")
    @classmethod
    def _validate_positive_amount(cls, value: Decimal) -> Decimal:
        if not value.is_finite() or value <= Decimal("0"):
            raise ValueError("amount must be positive")
        return value.quantize(Decimal("0.0001"))

    @field_validator("running_balance")
    @classmethod
    def _quantize_opt_balance(cls, value: Decimal | None) -> Decimal | None:
        if value is None or not value.is_finite():
            return None
        return value.quantize(Decimal("0.0001"))

    @field_validator("currency", mode="before")
    @classmethod
    def _norm_row_currency(cls, value: Any) -> str:
        return ExtractedTransactionItem._normalize_currency(value)

    @field_validator("occurred_at", mode="after")
    @classmethod
    def _tz_aware_row_dt(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    @field_validator("merchant", mode="before")
    @classmethod
    def _clean_row_merchant(cls, value: Any) -> str:
        cleaned = re.sub(r"\s+", " ", str(value or "")).strip()
        if not cleaned:
            raise ValueError("merchant must be non-empty")
        return cleaned[:255]


class ExtractedStatementPageBatch(BaseModel):
    """Structured output for a 1–2 page PDF statement chunk with optional balance anchors."""

    items: list[ExtractedStatementRow] = Field(default_factory=list)
    page_opening_balance: Decimal | None = None
    page_ending_balance: Decimal | None = None
    statement_total_due: Decimal | None = None
    is_financial_document: bool = True
    extraction_notes: str | None = None

    @field_validator(
        "page_opening_balance", "page_ending_balance", "statement_total_due", mode="before"
    )
    @classmethod
    def _coerce_opt_bal(cls, value: Any) -> Decimal | None:
        if value is None or value == "" or isinstance(value, bool):
            return None
        if isinstance(value, Decimal):
            return value.quantize(Decimal("0.0001")) if value.is_finite() else None
        if isinstance(value, (int, float)):
            d = Decimal(str(value))
            return d.quantize(Decimal("0.0001")) if d.is_finite() else None
        if isinstance(value, str):
            cleaned = re.sub(r"[^\d,.\-+]", "", value.strip()).replace(",", "")
            if not cleaned or cleaned in ("+", "-", "."):
                return None
            try:
                d = Decimal(cleaned)
                return d.quantize(Decimal("0.0001")) if d.is_finite() else None
            except InvalidOperation:
                return None
        return None


class DocumentExtractionResult(BaseModel):
    """Canonical Document IR returned by `IntakeRouter` across CSV/XLSX/PDF/Paste/Receipt."""

    batch: ExtractedTransactionBatch
    reconciliation: ReconciliationReport = Field(default_factory=ReconciliationReport)
    privacy_mode: PrivacyMode = "local_scrubbed_only"
    page_provenance: list[dict[str, Any]] = Field(default_factory=list)
    total_cost_usd: Decimal = Field(default=Decimal("0.000000"))
    extraction_tier: Literal["template", "llm"] = "template"
    skipped_points_rows: int = 0
    requires_password: bool = False
    password_error: bool = False
    latency_breakdown_ms: dict[str, int] = Field(default_factory=dict)


class CsvSchemaSpec(BaseModel):
    """Declarative column-mapping spec resolved once per tabular statement file."""

    header_hash: str = ""
    profile_name: str = "generic"
    date_col: int = Field(ge=0)
    time_col: int | None = Field(default=None, ge=0)
    merchant_cols: list[int] = Field(default_factory=list)
    note_col: int | None = Field(default=None, ge=0)
    amount_col: int | None = Field(default=None, ge=0)
    debit_col: int | None = Field(default=None, ge=0)
    credit_col: int | None = Field(default=None, ge=0)
    overseas_amount_col: int | None = Field(default=None, ge=0)
    overseas_currency_col: int | None = Field(default=None, ge=0)
    exchange_rate_col: int | None = Field(default=None, ge=0)
    currency_col: int | None = Field(default=None, ge=0)
    settlement_currency: str | None = Field(default=None, min_length=3, max_length=3)
    tx_type_col: int | None = Field(default=None, ge=0)
    direction_col: int | None = Field(default=None, ge=0)
    method_col: int | None = Field(default=None, ge=0)
    balance_col: int | None = Field(default=None, ge=0)
    external_ref_col: int | None = Field(default=None, ge=0)
    date_dayfirst: bool = False
    signed_positive_is_expense: bool = False
    institution_hint: str | None = None
    account_type_hint: Literal["bank", "credit_card", "e_wallet", "cash"] | None = None


class FieldSelectorSpec(BaseModel):
    """Declarative field selector: CSS or XPath + optional named regex (ZERO eval/exec)."""

    css: str | None = Field(default=None, max_length=300)
    xpath: str | None = Field(default=None, max_length=300)
    regex: str | None = Field(default=None, max_length=500)
    attribute: str | None = Field(default=None, max_length=64)
    required: bool = True
    default: str | None = None

    @field_validator("xpath")
    @classmethod
    def _validate_safe_xpath(cls, value: str | None) -> str | None:
        if value is None:
            return None
        lower = value.lower()
        for token in _FORBIDDEN_XPATH_TOKENS:
            if token in lower:
                raise ValueError(f"Forbidden XPath construct: {token}")
        return value

    @field_validator("regex")
    @classmethod
    def _validate_regex(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            re.compile(value)
        except re.error as exc:
            raise ValueError(f"Invalid regex pattern: {exc}") from exc
        return value

    @model_validator(mode="after")
    def _require_selector_or_default(self) -> FieldSelectorSpec:
        if not any((self.css, self.xpath, self.regex, self.default is not None)):
            raise ValueError(
                "FieldSelectorSpec must define at least one of css, xpath, regex, or default"
            )
        return self


class TemplateSpec(BaseModel):
    """Strictly declarative JSON specification for a bank/merchant email parser template."""

    sender_domain: str = Field(min_length=3, max_length=255)
    subject_regex: str = Field(min_length=1, max_length=500)
    dom_structure_hash: str = Field(min_length=16, max_length=64)
    item_container_css: str | None = Field(default=None, max_length=300)
    item_container_xpath: str | None = Field(default=None, max_length=300)
    fields: dict[str, FieldSelectorSpec]
    currency_hint: str | None = Field(default=None, min_length=3, max_length=3)
    tx_type_default: TxType = "expense"
    date_formats: list[str] = Field(
        default_factory=lambda: [
            "%Y/%m/%d %H:%M:%S",
            "%Y/%m/%d %H:%M",
            "%Y/%m/%d",
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d %H:%M",
            "%Y-%m-%d",
            "%d/%m/%Y %H:%M:%S",
            "%d/%m/%Y %H:%M",
            "%d/%m/%Y",
        ]
    )
    timezone_hint: str = "Asia/Tokyo"
    decimal_separator: Literal[".", ","] = "."
    thousands_separator: Literal[",", ".", " ", ""] = ","

    @field_validator("subject_regex")
    @classmethod
    def _validate_subject_regex(cls, value: str) -> str:
        try:
            re.compile(value)
        except re.error as exc:
            raise ValueError(f"Invalid subject_regex: {exc}") from exc
        return value

    @field_validator("item_container_xpath")
    @classmethod
    def _validate_container_xpath(cls, value: str | None) -> str | None:
        if value is None:
            return None
        lower = value.lower()
        for token in _FORBIDDEN_XPATH_TOKENS:
            if token in lower:
                raise ValueError(f"Forbidden XPath construct: {token}")
        return value

    @model_validator(mode="after")
    def _validate_required_fields(self) -> TemplateSpec:
        for req in ("amount", "merchant", "occurred_at"):
            if req not in self.fields:
                raise ValueError(f"TemplateSpec.fields must include '{req}'")
        return self


class ExtractionTelemetry(BaseModel):
    """Observability metadata for a single Pillar 1 extraction execution."""

    extraction_tier: Literal["template", "llm", "dropped_otp", "gmail_verify"]
    latency_ms: int = 0
    estimated_cost_usd: Decimal = Field(default=Decimal("0.000000"))
    template_id: uuid.UUID | None = None
    template_status: TemplateStatus | None = None
    template_version: int | None = None
    template_event: str | None = None
    shadow_agreed: bool | None = None
    llm_model: str | None = None
    trace_id: str | None = None


class PersistedTransactionSummary(BaseModel):
    """Compact summary returned by ingestion endpoints (never contains raw email PII)."""

    id: uuid.UUID
    tx_type: TxType
    amount_original: Decimal
    currency_original: str
    amount_base: Decimal | None = None
    fx_rate_to_base: Decimal | None = None
    occurred_at: datetime
    merchant_raw_sanitized: str
    source_channel: SourceChannel
    confidence_score: float
    status: str
    category_slug: str | None = None
    categorization_tier: str | None = None
    resolution_action: str = "none"
    primary_tx_id: uuid.UUID | None = None
    transfer_group_id: uuid.UUID | None = None
    account_id: uuid.UUID | None = None


class IngestResult(BaseModel):
    """Full structured response returned by `IngestionService` and Ingestion APIs."""

    job_id: uuid.UUID
    channel: SourceChannel
    action: Literal["ingested", "dropped_otp", "gmail_verify", "no_transactions"]
    telemetry: ExtractionTelemetry
    pii_redactions: int = 0
    pii_types: list[str] = Field(default_factory=list)
    injection_detected: bool = False
    injection_patterns: list[str] = Field(default_factory=list)
    gmail_verification: GmailVerificationInfo | None = None
    transactions_created: int = 0
    transactions_skipped_duplicate: int = 0
    transactions: list[PersistedTransactionSummary] = Field(default_factory=list)
