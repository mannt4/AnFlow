"""Pydantic models for the Tier 0 Local Privacy & Security Gate."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field


class PrivacyAction(StrEnum):
    PASS = "pass"
    DROP_OTP = "drop_otp"
    DROP_NON_TX = "drop_non_tx"
    GMAIL_VERIFY = "gmail_verify"


class GmailVerificationInfo(BaseModel):
    """Extracted Google Gmail auto-forwarding confirmation details."""

    confirmation_code: str | None = None
    confirmation_url: str | None = None
    forwarding_target: str | None = None


class PiiScrubResult(BaseModel):
    """Result of deterministic local PII scrubbing."""

    sanitized_text: str
    redactions_count: int = 0
    redaction_types: list[str] = Field(default_factory=list)
    card_last4_tokens: list[str] = Field(default_factory=list)


class InjectionCheckResult(BaseModel):
    """Result of untrusted-input framing and indirect prompt-injection heuristics."""

    detected: bool = False
    risk_score: float = Field(default=0.0, ge=0.0, le=1.0)
    matched_patterns: list[str] = Field(default_factory=list)
    framed_text: str


class PrivacyGateResult(BaseModel):
    """Unified output of PrivacyGate before any downstream extraction or logging."""

    action: PrivacyAction
    reason: str = ""
    sanitized_subject: str = ""
    sanitized_body_text: str = ""
    sanitized_body_html: str | None = None
    framed_body_text: str = ""
    gmail_verification: GmailVerificationInfo | None = None
    pii_redactions: int = 0
    pii_types: list[str] = Field(default_factory=list)
    card_last4_tokens: list[str] = Field(default_factory=list)
    injection_detected: bool = False
    injection_risk_score: float = Field(default=0.0, ge=0.0, le=1.0)
    injection_patterns: list[str] = Field(default_factory=list)
