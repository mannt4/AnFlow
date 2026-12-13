"""Tests for Layer 3 Zero-PII Online Eval Telemetry (`GET /api/v1/metrics/eval-summary`)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.core.database import DatabaseManager
from app.db.models import Category, IngestJob, Transaction, User


@pytest.mark.asyncio
async def test_eval_summary_aggregates_corrections_latency_curve_otps_and_enforces_rls_zero_pii(
    api_client: AsyncClient,
    db_manager: DatabaseManager,
    two_test_users: tuple[User, User],
) -> None:
    """Verify Layer 3 telemetry metrics, Day-1->Day-30 curve, RLS isolation, and Zero-PII."""
    user_a, user_b = two_test_users
    now_utc = datetime.now(UTC)

    async with db_manager.tenant_session(user_a.id) as session:
        cats = {c.slug: c.id for c in (await session.execute(select(Category))).scalars().all()}
        food_id = cats["food_dining"]
        shop_id = cats["shopping"]

        # Day-1 cohort (35..31 days ago): 4 transactions, 2 corrected (50% accuracy), 1 needs_review
        day1_txs = [
            Transaction(
                user_id=user_a.id,
                tx_type="expense",
                amount_original=Decimal("1200"),
                currency_original="JPY",
                fx_rate_to_base=Decimal("1"),
                amount_base=Decimal("1200"),
                occurred_at=now_utc - timedelta(days=35),
                merchant_raw_sanitized="SECRET_CLINIC_A",
                category_id=food_id,
                source_channel="email",
                confidence_score=1.0,
                status="auto_confirmed",
                metadata_json={"hitl_corrected": True, "categorization_tier": "llm_fallback"},
            ),
            Transaction(
                user_id=user_a.id,
                tx_type="expense",
                amount_original=Decimal("900"),
                currency_original="JPY",
                fx_rate_to_base=Decimal("1"),
                amount_base=Decimal("900"),
                occurred_at=now_utc - timedelta(days=34),
                merchant_raw_sanitized="SECRET_SHOP_B",
                category_id=shop_id,
                source_channel="email",
                confidence_score=0.92,
                status="auto_confirmed",
                metadata_json={"hitl_corrected": False, "categorization_tier": "llm_fallback"},
            ),
            Transaction(
                user_id=user_a.id,
                tx_type="expense",
                amount_original=Decimal("750"),
                currency_original="JPY",
                fx_rate_to_base=Decimal("1"),
                amount_base=Decimal("750"),
                occurred_at=now_utc - timedelta(days=33),
                merchant_raw_sanitized="SECRET_VENDOR_C",
                category_id=food_id,
                source_channel="email",
                confidence_score=0.60,
                status="needs_review",
                metadata_json={"categorization_tier": "llm_fallback"},
            ),
            Transaction(
                user_id=user_a.id,
                tx_type="expense",
                amount_original=Decimal("680"),
                currency_original="JPY",
                fx_rate_to_base=Decimal("1"),
                amount_base=Decimal("680"),
                occurred_at=now_utc - timedelta(days=32),
                merchant_raw_sanitized="SEVEN-ELEVEN TOKYO",
                category_id=food_id,
                source_channel="email",
                confidence_score=0.95,
                status="auto_confirmed",
                metadata_json={"categorization_tier": "universal_chain"},
            ),
        ]

        # Day-30 cohort (days 3..1 ago, i.e. >= 21 days after first tx): 4 auto-confirmed, 0 edits!
        day30_txs = [
            Transaction(
                user_id=user_a.id,
                tx_type="expense",
                amount_original=Decimal("1100"),
                currency_original="JPY",
                fx_rate_to_base=Decimal("1"),
                amount_base=Decimal("1100"),
                occurred_at=now_utc - timedelta(days=3),
                merchant_raw_sanitized="SECRET_CLINIC_A",
                category_id=shop_id,
                source_channel="email",
                confidence_score=0.99,
                status="auto_confirmed",
                metadata_json={"categorization_tier": "user_rule"},
            ),
            Transaction(
                user_id=user_a.id,
                tx_type="expense",
                amount_original=Decimal("1300"),
                currency_original="JPY",
                fx_rate_to_base=Decimal("1"),
                amount_base=Decimal("1300"),
                occurred_at=now_utc - timedelta(days=2),
                merchant_raw_sanitized="RAMEN SHIBUYA",
                category_id=food_id,
                source_channel="email",
                confidence_score=0.96,
                status="auto_confirmed",
                metadata_json={"categorization_tier": "pgvector_memory"},
            ),
            Transaction(
                user_id=user_a.id,
                tx_type="expense",
                amount_original=Decimal("800"),
                currency_original="JPY",
                fx_rate_to_base=Decimal("1"),
                amount_base=Decimal("800"),
                occurred_at=now_utc - timedelta(days=1),
                merchant_raw_sanitized="STARBUCKS MEGURO",
                category_id=food_id,
                source_channel="email",
                confidence_score=0.95,
                status="auto_confirmed",
                metadata_json={"categorization_tier": "pgvector_memory"},
            ),
            Transaction(
                user_id=user_a.id,
                tx_type="expense",
                amount_original=Decimal("500"),
                currency_original="JPY",
                fx_rate_to_base=Decimal("1"),
                amount_base=Decimal("500"),
                occurred_at=now_utc - timedelta(hours=4),
                merchant_raw_sanitized="LAWSON TOKYO",
                category_id=food_id,
                source_channel="email",
                confidence_score=0.94,
                status="auto_confirmed",
                metadata_json={"categorization_tier": "universal_chain"},
            ),
        ]
        session.add_all([*day1_txs, *day30_txs])

        # Seed IngestJobs: 8 template hits (8..18ms), 2 LLM calls (1100..1500ms), 3 OTP drops,
        # 1 gmail_verify, and 2 opt-in parse-error reports
        jobs: list[IngestJob] = []
        for lat in (8, 9, 10, 11, 12, 14, 16, 18):
            jobs.append(
                IngestJob(
                    user_id=user_a.id,
                    channel="email",
                    job_type="ingest",
                    status="done",
                    attempts=1,
                    extraction_tier="template",
                    latency_ms=lat,
                    estimated_cost_usd=Decimal("0.000000"),
                    completed_at=now_utc,
                )
            )
        for lat, cost in ((1100, "0.000180"), (1500, "0.000220")):
            jobs.append(
                IngestJob(
                    user_id=user_a.id,
                    channel="email",
                    job_type="ingest",
                    status="done",
                    attempts=1,
                    extraction_tier="llm",
                    latency_ms=lat,
                    estimated_cost_usd=Decimal(cost),
                    completed_at=now_utc,
                )
            )
        for _ in range(3):
            jobs.append(
                IngestJob(
                    user_id=user_a.id,
                    channel="email",
                    job_type="ingest",
                    status="done",
                    attempts=1,
                    extraction_tier="dropped_otp",
                    latency_ms=1,
                    estimated_cost_usd=Decimal("0.000000"),
                    completed_at=now_utc,
                )
            )
        jobs.append(
            IngestJob(
                user_id=user_a.id,
                channel="email",
                job_type="ingest",
                status="done",
                attempts=1,
                extraction_tier="gmail_verify",
                latency_ms=2,
                estimated_cost_usd=Decimal("0.000000"),
                completed_at=now_utc,
            )
        )
        for cat_err in ("wrong_amount", "wrong_merchant"):
            jobs.append(
                IngestJob(
                    user_id=user_a.id,
                    channel="email",
                    job_type="parse_error_report",
                    status="done",
                    attempts=1,
                    error_code=cat_err,
                    payload_json={"redacted_snippet": "NEVER_EXPOSE_IN_SUMMARY"},
                    completed_at=now_utc,
                )
            )
        session.add_all(jobs)
        await session.flush()
        editable_tx_id = day1_txs[1].id

    # User A edits a Day-1 transaction via PATCH -> should increment user_corrected_count
    patch_resp = await api_client.patch(
        f"/api/v1/ledger/transactions/{editable_tx_id}",
        headers={"X-User-Id": str(user_a.id)},
        json={"merchant_normalized": "SECRET_SHOP_B_EDITED"},
    )
    assert patch_resp.status_code == 200

    # Query GET /api/v1/metrics/eval-summary for User A
    resp_a = await api_client.get(
        "/api/v1/metrics/eval-summary",
        headers={"X-User-Id": str(user_a.id)},
    )
    assert resp_a.status_code == 200
    body_a = resp_a.json()
    raw_json_a = json.dumps(body_a)

    # Zero-PII assertions: no merchant names, emails, or parse-error snippets leak!
    assert body_a["pii_included"] is False
    for forbidden in ("SECRET_CLINIC_A", "SECRET_SHOP_B", "NEVER_EXPOSE_IN_SUMMARY", user_a.email):
        assert forbidden not in raw_json_a

    # Implicit user correction rate: 8 total (1 needs_review, 2 corrected, 5 auto-accepted -> 2/7)
    assert body_a["total_transactions"] == 8
    assert body_a["user_corrected_count"] == 2
    assert body_a["auto_accepted_count"] == 5
    assert body_a["pending_review_count"] == 1
    assert body_a["implicit_correction_rate_pct"] == pytest.approx(28.57, abs=0.05)
    assert body_a["auto_accept_precision_pct"] == pytest.approx(71.43, abs=0.05)

    # Template hit rate & latency percentiles (8 template hits / 10 extracted = 80.0%)
    assert body_a["template_hits"] == 8
    assert body_a["llm_calls"] == 2
    assert body_a["template_hit_rate_pct"] == 80.0
    assert body_a["tier1_latency"]["p50_ms"] <= 14
    assert body_a["tier1_latency"]["p95_ms"] <= 18
    assert body_a["tier2_latency"]["p50_ms"] >= 1100
    assert body_a["tier2_latency"]["p95_ms"] >= 1500
    assert Decimal(body_a["total_estimated_cost_usd"]) == Decimal("0.000400")
    assert Decimal(body_a["estimated_cost_per_1k_tx_usd"]) == Decimal("0.040000")

    # Day-1 vs Day-30 Active-Learning Lift Curve
    curve = body_a["active_learning_curve"]
    assert curve["day1_window"]["tx_count"] == 4
    assert curve["day30_window"]["tx_count"] == 4
    assert curve["day30_window"]["auto_accept_accuracy_pct"] == 100.0
    assert curve["day1_window"]["auto_accept_accuracy_pct"] < 50.0
    assert curve["accuracy_lift_pct"] > 50.0
    assert curve["day30_window"]["zero_cost_categorization_pct"] == 100.0

    # Privacy gate & parse-error flywheel counters
    assert body_a["otp_dropped_count"] == 3
    assert body_a["forwarding_verify_intercepted_count"] == 1
    assert body_a["parse_error_reports_count"] == 2
    assert body_a["parse_error_by_category"] == {"wrong_amount": 1, "wrong_merchant": 1}

    # Strict RLS Tenant Isolation: User B must see 0 of User A's transactions/jobs!
    resp_b = await api_client.get(
        "/api/v1/metrics/eval-summary",
        headers={"X-User-Id": str(user_b.id)},
    )
    assert resp_b.status_code == 200
    body_b = resp_b.json()
    assert body_b["total_transactions"] == 0
    assert body_b["total_ingest_jobs"] == 0
    assert body_b["otp_dropped_count"] == 0
    assert body_b["parse_error_reports_count"] == 0
