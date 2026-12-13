"""Tier 0 Local Privacy & Security Gate.

Runs 100% locally BEFORE any external LLM call, database persistence, or trace log.
"""

from app.privacy.gate import PrivacyGate
from app.privacy.gmail_verifier import detect_gmail_forwarding_verification
from app.privacy.injection_guard import frame_untrusted_text, inspect_prompt_injection
from app.privacy.models import (
    GmailVerificationInfo,
    InjectionCheckResult,
    PiiScrubResult,
    PrivacyAction,
    PrivacyGateResult,
)
from app.privacy.otp_dropper import (
    is_otp_or_auth_email,
    is_promotional_or_statement_summary_email,
)
from app.privacy.pii_scrubber import scrub_html_pii, scrub_tabular_cell, scrub_text_pii

__all__ = [
    "GmailVerificationInfo",
    "InjectionCheckResult",
    "PiiScrubResult",
    "PrivacyAction",
    "PrivacyGate",
    "PrivacyGateResult",
    "detect_gmail_forwarding_verification",
    "frame_untrusted_text",
    "inspect_prompt_injection",
    "is_otp_or_auth_email",
    "is_promotional_or_statement_summary_email",
    "scrub_html_pii",
    "scrub_tabular_cell",
    "scrub_text_pii",
]
