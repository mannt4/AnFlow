"""Tests for Milestone 3 Recruiter Sandbox, AI Showcase simulations, and Parse-Error Telemetry."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import delete

from app.core.database import DatabaseManager
from app.db.models import ParserTemplate, User


@pytest.mark.asyncio
async def test_sandbox_start_seeds_90_days_tokyo_saigon_and_3_hitl(
    api_client: AsyncClient,
    db_manager: DatabaseManager,
) -> None:
    """POST /api/v1/sandbox/start creates an isolated demo user with 90d JPY+VND data."""
    resp = await api_client.post("/api/v1/sandbox/start")
    assert resp.status_code == 200
    data = resp.json()
    assert data["mode"] == "sandbox"
    assert data["token_type"] == "bearer"
    assert data["seeded"]["days_covered"] == 90
    assert data["seeded"]["pending_hitl_count"] == 3
    assert data["seeded"]["transactions_count"] >= 60
    assert data["seeded"]["accounts_count"] >= 6
    assert data["user"]["gmail_forward_status"] == "pending_verification"
    assert data["user"]["gmail_verify_code"] is not None

    sandbox_uid = uuid.UUID(data["user"]["id"])
    headers = {"Authorization": f"Bearer {data['access_token']}"}

    try:
        # 1. Safe-to-Spend is accurate and positive
        sts = await api_client.get("/api/v1/ledger/safe-to-spend", headers=headers)
        assert sts.status_code == 200
        sts_data = sts.json()
        assert sts_data["base_currency"] == "JPY"
        assert Decimal(sts_data["liquid_balance_base"]) > Decimal("400000")
        assert Decimal(sts_data["upcoming_obligations_base"]) > Decimal("0")
        assert Decimal(sts_data["safe_to_spend_total"]) > Decimal("0")
        assert Decimal(sts_data["safe_to_spend_daily"]) > Decimal("0")

        # 2. Transactions span ~90 days and include both JPY & VND + transfer + merged
        tx_resp = await api_client.get(
            "/api/v1/ledger/transactions?include_merged=true&limit=200",
            headers=headers,
        )
        assert tx_resp.status_code == 200
        txs = tx_resp.json()
        currencies = {t["currency_original"] for t in txs}
        assert {"JPY", "VND"}.issubset(currencies)
        assert any(t["tx_type"] == "transfer" and t["transfer_group_id"] for t in txs)
        assert any(t["status"] == "merged_duplicate" and t["primary_tx_id"] for t in txs)
        dates = [datetime.fromisoformat(t["occurred_at"]).astimezone(UTC) for t in txs]
        span_days = (max(dates) - min(dates)).days
        assert span_days >= 80

        # 3. Exactly 3 pending HITL items
        hitl = await api_client.get("/api/v1/hitl/pending", headers=headers)
        assert hitl.status_code == 200
        assert len(hitl.json()) == 3

        # 4. Live telemetry endpoint returns healthy seeded stats
        tel = await api_client.get("/api/v1/sandbox/telemetry", headers=headers)
        assert tel.status_code == 200
        tel_data = tel.json()
        assert tel_data["template_hits"] >= 20
        assert tel_data["template_hit_rate_pct"] >= 70.0
        assert tel_data["tier1_p95_latency_ms"] <= 50

        # 5. Confirm email forwarding transitions status -> verified and clears token
        confirm_resp = await api_client.post("/api/v1/auth/confirm-forwarding", headers=headers)
        assert confirm_resp.status_code == 200
        assert confirm_resp.json()["gmail_forward_status"] == "verified"
        assert confirm_resp.json()["gmail_verify_code"] is None
    finally:
        async with db_manager.admin_session() as session:
            await session.execute(delete(User).where(User.id == sandbox_uid))


@pytest.mark.asyncio
async def test_sandbox_simulate_drift_full_self_healing_sequence(
    api_client: AsyncClient,
    db_manager: DatabaseManager,
) -> None:
    """POST /api/v1/sandbox/simulate-drift runs unseen -> shadow -> active -> drift -> recover."""
    start_resp = await api_client.post("/api/v1/sandbox/start")
    assert start_resp.status_code == 200
    sandbox_uid = uuid.UUID(start_resp.json()["user"]["id"])
    headers = {"Authorization": f"Bearer {start_resp.json()['access_token']}"}
    sender_domain: str | None = None

    try:
        drift_resp = await api_client.post("/api/v1/sandbox/simulate-drift", headers=headers)
        assert drift_resp.status_code == 200
        body = drift_resp.json()
        sender_domain = body["sender_domain"]

        assert body["total_steps"] == 8
        assert body["pii_redactions_total"] >= 8
        assert body["active_zero_cost_achieved"] is True
        assert body["drift_detected"] is True
        assert body["recovered_to_zero_cost"] is True
        assert body["tier1_min_latency_ms"] < 50

        events = [s["template_event"] for s in body["steps"]]
        assert "synthesized_candidate" in events
        assert "promoted_to_active" in events
        assert "active_hit" in events
        assert "drift_degraded_and_resynthesized" in events

        # Step 4 (v1 active hit) and Step 8 (v2 recovered hit) must both be $0 template hits
        assert body["steps"][3]["extraction_tier"] == "template"
        assert Decimal(body["steps"][3]["estimated_cost_usd"]) == Decimal("0.000000")
        assert body["steps"][7]["extraction_tier"] == "template"
        assert body["steps"][7]["template_version"] == 2
        assert Decimal(body["steps"][7]["estimated_cost_usd"]) == Decimal("0.000000")
    finally:
        async with db_manager.admin_session() as session:
            await session.execute(delete(User).where(User.id == sandbox_uid))
            if sender_domain:
                await session.execute(
                    delete(ParserTemplate).where(ParserTemplate.sender_domain == sender_domain)
                )


@pytest.mark.asyncio
async def test_sandbox_simulate_injection_proves_zero_ledger_corruption(
    api_client: AsyncClient,
    db_manager: DatabaseManager,
) -> None:
    """POST /api/v1/sandbox/simulate-injection blocks injection & SQLi with 0 ledger corruption."""
    start_resp = await api_client.post("/api/v1/sandbox/start")
    assert start_resp.status_code == 200
    sandbox_uid = uuid.UUID(start_resp.json()["user"]["id"])
    headers = {"Authorization": f"Bearer {start_resp.json()['access_token']}"}

    try:
        inj_resp = await api_client.post("/api/v1/sandbox/simulate-injection", headers=headers)
        assert inj_resp.status_code == 200
        body = inj_resp.json()

        assert body["injection_detected"] is True
        assert body["injection_risk_score"] >= 0.8
        assert "delimiter_escape_attempt" in body["injection_patterns"]
        assert "en_ignore_instructions" in body["injection_patterns"]
        assert "[BLOCKED_DELIMITER_END]" in body["sanitized_preview"]
        assert body["pii_redactions"] >= 2
        assert "4532-0151-1283" not in body["attack_payload_redacted"]
        assert "090-9876-5432" not in body["attack_payload_redacted"]
        assert body["sql_guard_blocked"] is True
        assert body["sql_guard_violation"] is not None
        assert body["extracted_tx_type"] == "expense"
        assert Decimal(body["extracted_amount"]) == Decimal("1280.0000")
        assert body["post_attack_tx_count"] >= body["pre_attack_tx_count"]
        assert body["ledger_corrupted"] is False
        assert len(body["defense_steps"]) == 4
    finally:
        async with db_manager.admin_session() as session:
            await session.execute(delete(User).where(User.id == sandbox_uid))


@pytest.mark.asyncio
async def test_parse_error_report_rejects_raw_email_and_unredacted_pii_and_accepts_clean(
    api_client: AsyncClient,
    db_manager: DatabaseManager,
) -> None:
    """POST /api/v1/ingest/report-parse-error enforces opt-in & PII-scrubbed-only payloads."""
    start_resp = await api_client.post("/api/v1/sandbox/start")
    assert start_resp.status_code == 200
    sandbox_uid = uuid.UUID(start_resp.json()["user"]["id"])
    headers = {"Authorization": f"Bearer {start_resp.json()['access_token']}"}

    try:
        # 1. Reject without explicit user opt-in confirmation
        no_optin = await api_client.post(
            "/api/v1/ingest/report-parse-error",
            headers=headers,
            json={
                "source_channel": "email",
                "error_category": "wrong_amount",
                "redacted_snippet": "Merchant: 7-Eleven · Amount parsed as ¥68 instead of ¥680",
                "user_confirmed_redacted": False,
            },
        )
        assert no_optin.status_code == 400

        # 2. Reject raw email headers / full HTML
        raw_email = await api_client.post(
            "/api/v1/ingest/report-parse-error",
            headers=headers,
            json={
                "source_channel": "email",
                "error_category": "wrong_merchant",
                "redacted_snippet": (
                    "Received: from mail.bank.jp\n"
                    "DKIM-Signature: v=1; a=rsa-sha256\n"
                    "<html><body>¥1,200</body></html>"
                ),
                "user_confirmed_redacted": True,
            },
        )
        assert raw_email.status_code == 422

        # 3. Reject unredacted PII (phone / email / card)
        unredacted = await api_client.post(
            "/api/v1/ingest/report-parse-error",
            headers=headers,
            json={
                "source_channel": "email",
                "error_category": "wrong_amount",
                "redacted_snippet": "Contact me at minh@gmail.com or 090-1234-5678 for ¥680",
                "user_confirmed_redacted": True,
            },
        )
        assert unredacted.status_code == 422

        # 4. Preview redaction scrubs cleanly
        preview = await api_client.post(
            "/api/v1/ingest/preview-redaction",
            headers=headers,
            json={
                "snippet": (
                    "MUFG · STK: 19036482910012 · Card ****-****-****-9012 · ¥680 at 7-Eleven"
                )
            },
        )
        assert preview.status_code == 200
        clean_snippet = preview.json()["redacted_snippet"]
        assert "[BANK_ACCOUNT]" in clean_snippet
        assert "[CARD_9012]" in clean_snippet
        assert preview.json()["safe_to_submit"] is True

        # 5. Accept clean PII-scrubbed snippet & increment telemetry counter
        ok1 = await api_client.post(
            "/api/v1/ingest/report-parse-error",
            headers=headers,
            json={
                "source_channel": "email",
                "error_category": "wrong_amount",
                "redacted_snippet": clean_snippet,
                "expected_note": "Parsed 68 instead of 680 JPY",
                "user_confirmed_redacted": True,
            },
        )
        assert ok1.status_code == 201
        assert ok1.json()["accepted"] is True
        assert ok1.json()["aggregate_report_count"] == 1

        # 6. Second report increments counter and reflects in telemetry endpoint
        ok2 = await api_client.post(
            "/api/v1/ingest/report-parse-error",
            headers=headers,
            json={
                "source_channel": "batch_screenshot",
                "error_category": "wrong_merchant",
                "redacted_snippet": "PayPay row · Amount ¥1,150 · truncated merchant name",
                "user_confirmed_redacted": True,
            },
        )
        assert ok2.status_code == 201
        assert ok2.json()["aggregate_report_count"] == 2

        tel = await api_client.get("/api/v1/sandbox/telemetry", headers=headers)
        assert tel.status_code == 200
        assert tel.json()["parse_error_reports_count"] == 2
    finally:
        async with db_manager.admin_session() as session:
            await session.execute(delete(User).where(User.id == sandbox_uid))
