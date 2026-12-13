"""Unified Tier 0 Local Privacy & Security Gate orchestrator."""

from __future__ import annotations

from app.privacy.gmail_verifier import detect_gmail_forwarding_verification
from app.privacy.injection_guard import frame_untrusted_text, inspect_prompt_injection
from app.privacy.models import PiiScrubResult, PrivacyAction, PrivacyGateResult
from app.privacy.otp_dropper import (
    is_otp_or_auth_email,
    is_promotional_or_statement_summary_email,
)
from app.privacy.pii_scrubber import scrub_html_pii, scrub_tabular_cell, scrub_text_pii


class PrivacyGate:
    """Executes all local privacy & security filters prior to extraction or logging.

    Order of operations for emails:
    1. Gmail Forwarding Confirmation Interceptor (runs BEFORE OTP dropper so Google's
       confirmation code email is captured cleanly and raw payload dropped).
    2. OTP / 2FA / Password Reset Dropper (VN / JP / EN).
    3. Deterministic Local PII Scrubber on subject, plain text, and DOM-preserving HTML.
    4. Untrusted Input Guard (indirect prompt-injection heuristics + delimiter framing).
    """

    def process_email(
        self,
        *,
        sender: str,
        subject: str,
        body_text: str = "",
        body_html: str | None = None,
    ) -> PrivacyGateResult:
        # Step 1: Intercept Gmail forwarding confirmation emails
        gmail_info = detect_gmail_forwarding_verification(
            sender=sender,
            subject=subject,
            body_text=body_text,
            body_html=body_html,
        )
        if gmail_info is not None:
            return PrivacyGateResult(
                action=PrivacyAction.GMAIL_VERIFY,
                reason="gmail_forwarding_verification_intercepted",
                gmail_verification=gmail_info,
            )

        # Step 2: Drop OTP / 2FA / password reset / login security alerts
        should_drop, drop_reason = is_otp_or_auth_email(
            subject=subject,
            body_text=body_text,
            body_html=body_html,
        )
        if should_drop:
            return PrivacyGateResult(
                action=PrivacyAction.DROP_OTP,
                reason=drop_reason,
            )

        # Step 2b: Drop promotional ads & monthly statement balance summaries BEFORE Template/LLM
        drop_non_tx, non_tx_reason = is_promotional_or_statement_summary_email(
            subject=subject,
            body_text=body_text,
            body_html=body_html,
        )
        if drop_non_tx:
            return PrivacyGateResult(
                action=PrivacyAction.DROP_NON_TX,
                reason=non_tx_reason,
            )

        # Step 3: Local deterministic PII scrubbing
        subject_scrub = scrub_text_pii(subject or "")
        text_scrub = scrub_text_pii(body_text or "")
        html_scrub = scrub_html_pii(body_html) if body_html else None

        pii_redactions = subject_scrub.redactions_count + text_scrub.redactions_count
        pii_types: set[str] = set(subject_scrub.redaction_types) | set(text_scrub.redaction_types)
        card_tokens: list[str] = list(subject_scrub.card_last4_tokens)
        for tok in text_scrub.card_last4_tokens:
            if tok not in card_tokens:
                card_tokens.append(tok)

        sanitized_html: str | None = None
        if html_scrub is not None:
            sanitized_html = html_scrub.sanitized_text
            pii_redactions += html_scrub.redactions_count
            pii_types.update(html_scrub.redaction_types)
            for tok in html_scrub.card_last4_tokens:
                if tok not in card_tokens:
                    card_tokens.append(tok)

        # Step 4: Untrusted input framing & prompt-injection inspection
        combined_sanitized = "\n".join(
            part
            for part in (
                subject_scrub.sanitized_text,
                text_scrub.sanitized_text,
                sanitized_html or "",
            )
            if part
        )
        injection_check = inspect_prompt_injection(
            combined_sanitized,
            context_label="email_ingest",
        )
        framed_text = frame_untrusted_text(
            text_scrub.sanitized_text or subject_scrub.sanitized_text
        )

        return PrivacyGateResult(
            action=PrivacyAction.PASS,
            reason="passed_privacy_gate",
            sanitized_subject=subject_scrub.sanitized_text,
            sanitized_body_text=text_scrub.sanitized_text,
            sanitized_body_html=sanitized_html,
            framed_body_text=framed_text,
            pii_redactions=pii_redactions,
            pii_types=sorted(pii_types),
            card_last4_tokens=card_tokens,
            injection_detected=injection_check.detected,
            injection_risk_score=injection_check.risk_score,
            injection_patterns=injection_check.matched_patterns,
        )

    def scrub_cell(self, value: str, *, column_role: str = "generic") -> PiiScrubResult:
        """Scrub a single tabular cell in isolation according to its semantic column role."""
        return scrub_tabular_cell(value, column_role=column_role)

    def process_text(self, text: str, *, context_label: str = "text_ingest") -> PrivacyGateResult:
        """Scrub PII and frame quick-text, voice transcripts, or CSV/PDF text."""
        scrub = scrub_text_pii(text or "")
        injection_check = inspect_prompt_injection(
            scrub.sanitized_text,
            context_label=context_label,
        )
        return PrivacyGateResult(
            action=PrivacyAction.PASS,
            reason="passed_privacy_gate",
            sanitized_body_text=scrub.sanitized_text,
            framed_body_text=injection_check.framed_text,
            pii_redactions=scrub.redactions_count,
            pii_types=scrub.redaction_types,
            card_last4_tokens=scrub.card_last4_tokens,
            injection_detected=injection_check.detected,
            injection_risk_score=injection_check.risk_score,
            injection_patterns=injection_check.matched_patterns,
        )
