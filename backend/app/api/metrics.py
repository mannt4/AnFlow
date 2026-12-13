"""Layer 3: Zero-PII Online Production Evaluation Telemetry API (`/api/v1/metrics`).

Exposes aggregate, strictly PII-free quality & efficiency telemetry backed by PostgreSQL
RLS-scoped `transactions` and `ingest_jobs` tables:
- Implicit User Correction Rate (edited/corrected transactions vs. auto-accepted)
- Real Template Hit Rate & P50/P95 ingestion latency (Tier 1 Declarative vs. Tier 2 LLM)
- Day-1 vs. Day-30 Active-Learning accuracy & auto-confirm lift curve
- OTP dropped count & forwarding verification intercepts
- Opt-in redacted parse-error report counter (counts by category only — ZERO snippets/PII)
"""

from __future__ import annotations

import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.auth import get_current_user_id
from app.core.database import DatabaseManager, get_db_manager
from app.db.models import IngestJob, Transaction

router = APIRouter(prefix="/api/v1/metrics", tags=["metrics"])

_ZERO_COST_CAT_TIERS: frozenset[str] = frozenset(
    {"user_rule", "pgvector_memory", "universal_chain", "transfer_default", "adjustment_default"}
)


class LatencyPercentiles(BaseModel):
    count: int = 0
    p50_ms: int = 0
    p95_ms: int = 0
    avg_ms: int = 0


class ActiveLearningWindowStats(BaseModel):
    label: str
    tx_count: int = 0
    auto_confirmed_count: int = 0
    corrected_count: int = 0
    auto_confirm_rate_pct: float = 0.0
    correction_rate_pct: float = 0.0
    auto_accept_accuracy_pct: float = 0.0
    zero_cost_categorization_pct: float = 0.0


class ActiveLearningCurve(BaseModel):
    day1_window: ActiveLearningWindowStats
    day30_window: ActiveLearningWindowStats
    accuracy_lift_pct: float | None = None
    auto_confirm_lift_pct: float | None = None
    cohort_span_days: int = 0


class EvalSummaryResponse(BaseModel):
    """Strict zero-PII aggregate Layer 3 online production evaluation telemetry."""

    generated_at: datetime
    window_days: int
    pii_included: Literal[False] = False

    # 1. Implicit User Correction Rate
    total_transactions: int = 0
    auto_accepted_count: int = 0
    user_corrected_count: int = 0
    pending_review_count: int = 0
    implicit_correction_rate_pct: float = 0.0
    auto_accept_precision_pct: float = 0.0

    # 2. Real Template Hit Rate & Latency (Tier 1 vs Tier 2)
    total_ingest_jobs: int = 0
    template_hits: int = 0
    llm_calls: int = 0
    template_hit_rate_pct: float = 0.0
    tier1_latency: LatencyPercentiles = Field(default_factory=LatencyPercentiles)
    tier2_latency: LatencyPercentiles = Field(default_factory=LatencyPercentiles)
    total_estimated_cost_usd: Decimal = Field(default=Decimal("0.000000"))
    estimated_cost_per_1k_tx_usd: Decimal = Field(default=Decimal("0.000000"))

    # 3. Day-1 vs Day-30 Active-Learning Curve
    active_learning_curve: ActiveLearningCurve

    # 4. Tier 0 Privacy Gate Counters
    otp_dropped_count: int = 0
    forwarding_verify_intercepted_count: int = 0

    # 5. Opt-in Redacted Parse-Error Flywheel Counters (zero raw text)
    parse_error_reports_count: int = 0
    parse_error_by_category: dict[str, int] = Field(default_factory=dict)


def _compute_percentiles(values: list[int]) -> LatencyPercentiles:
    if not values:
        return LatencyPercentiles()
    ordered = sorted(values)
    n = len(ordered)
    p50 = ordered[min(n - 1, int(round(0.50 * (n - 1))))]
    p95 = ordered[min(n - 1, int(round(0.95 * (n - 1))))]
    avg = int(round(sum(ordered) / n))
    return LatencyPercentiles(count=n, p50_ms=p50, p95_ms=p95, avg_ms=avg)


def _is_user_corrected(tx: Transaction) -> bool:
    meta = tx.metadata_json or {}
    return bool(meta.get("hitl_corrected") is True or meta.get("user_edited") is True)


def _summarize_cohort(label: str, rows: list[Transaction]) -> ActiveLearningWindowStats:
    if not rows:
        return ActiveLearningWindowStats(label=label)
    total = len(rows)
    auto_conf = sum(1 for t in rows if t.status == "auto_confirmed")
    corrected = sum(1 for t in rows if _is_user_corrected(t))
    accepted_uncorrected = sum(
        1 for t in rows if t.status == "auto_confirmed" and not _is_user_corrected(t)
    )
    resolved_denom = accepted_uncorrected + corrected
    corr_rate = round((corrected / resolved_denom) * 100.0, 2) if resolved_denom else 0.0
    acc_rate = round(100.0 - corr_rate, 2) if resolved_denom else 0.0

    zero_cost_cat = sum(
        1
        for t in rows
        if str((t.metadata_json or {}).get("categorization_tier") or "") in _ZERO_COST_CAT_TIERS
    )
    return ActiveLearningWindowStats(
        label=label,
        tx_count=total,
        auto_confirmed_count=auto_conf,
        corrected_count=corrected,
        auto_confirm_rate_pct=round((auto_conf / total) * 100.0, 2),
        correction_rate_pct=corr_rate,
        auto_accept_accuracy_pct=acc_rate,
        zero_cost_categorization_pct=round((zero_cost_cat / total) * 100.0, 2),
    )


@router.get("/eval-summary", response_model=EvalSummaryResponse)
async def get_eval_summary(
    window_days: int = Query(default=90, ge=7, le=365),
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> EvalSummaryResponse:
    """Return zero-PII Layer 3 production evaluation telemetry for the authenticated tenant."""
    now_utc = datetime.now(UTC)
    cutoff = now_utc - timedelta(days=window_days)

    async with db.readonly_tenant_session(user_id) as session:
        tx_rows = list(
            (
                await session.execute(
                    select(Transaction)
                    .where(
                        Transaction.occurred_at >= cutoff,
                        Transaction.status != "merged_duplicate",
                        Transaction.source_channel != "reconciliation",
                    )
                    .order_by(Transaction.occurred_at.asc())
                )
            )
            .scalars()
            .all()
        )
        job_rows = list(
            (
                await session.execute(
                    select(IngestJob).where(IngestJob.created_at >= cutoff)
                )
            )
            .scalars()
            .all()
        )

    # 1. Implicit User Correction Rate
    corrected_count = sum(1 for t in tx_rows if _is_user_corrected(t))
    auto_accepted_count = sum(
        1 for t in tx_rows if t.status == "auto_confirmed" and not _is_user_corrected(t)
    )
    pending_review_count = sum(1 for t in tx_rows if t.status == "needs_review")
    resolved_total = auto_accepted_count + corrected_count
    correction_rate_pct = (
        round((corrected_count / resolved_total) * 100.0, 2) if resolved_total else 0.0
    )
    auto_accept_precision_pct = (
        round((auto_accepted_count / resolved_total) * 100.0, 2) if resolved_total else 0.0
    )

    # 2. Ingestion Jobs: Template Hit Rate, Tier 1 vs Tier 2 P50/P95 Latency, Cost, OTPs, Errors
    ingest_jobs = [j for j in job_rows if j.job_type == "ingest"]
    parse_error_jobs = [j for j in job_rows if j.job_type == "parse_error_report"]

    t1_jobs = [j for j in ingest_jobs if j.extraction_tier == "template"]
    t2_jobs = [j for j in ingest_jobs if j.extraction_tier == "llm"]
    otp_jobs = [j for j in ingest_jobs if j.extraction_tier == "dropped_otp"]
    verify_jobs = [j for j in ingest_jobs if j.extraction_tier == "gmail_verify"]

    extracted_jobs = len(t1_jobs) + len(t2_jobs)
    hit_rate_pct = round((len(t1_jobs) / extracted_jobs) * 100.0, 2) if extracted_jobs else 0.0

    tier1_lat = _compute_percentiles(
        [int(j.latency_ms) for j in t1_jobs if j.latency_ms is not None]
    )
    tier2_lat = _compute_percentiles(
        [int(j.latency_ms) for j in t2_jobs if j.latency_ms is not None]
    )

    total_cost = sum(
        (Decimal(j.estimated_cost_usd) for j in ingest_jobs),
        Decimal("0.000000"),
    )
    cost_per_1k = (
        (total_cost / Decimal(extracted_jobs) * Decimal("1000")).quantize(
            Decimal("0.000001"), rounding=ROUND_HALF_UP
        )
        if extracted_jobs
        else Decimal("0.000000")
    )

    # 3. Day-1 vs Day-30 Active-Learning Accuracy Curve
    if tx_rows:
        first_ts = tx_rows[0].occurred_at
        last_ts = tx_rows[-1].occurred_at
        span_days = max(0, (last_ts - first_ts).days)
        day1_cutoff = first_ts + timedelta(days=7)
        day30_start = first_ts + timedelta(days=21)
        day1_rows = [t for t in tx_rows if t.occurred_at < day1_cutoff]
        day30_rows = [t for t in tx_rows if t.occurred_at >= day30_start]
    else:
        span_days = 0
        day1_rows = []
        day30_rows = []

    day1_stats = _summarize_cohort("day_1_to_7", day1_rows)
    day30_stats = _summarize_cohort("day_22_plus", day30_rows)

    acc_lift: float | None = None
    auto_lift: float | None = None
    if day1_stats.tx_count > 0 and day30_stats.tx_count > 0:
        acc_lift = round(
            day30_stats.auto_accept_accuracy_pct - day1_stats.auto_accept_accuracy_pct, 2
        )
        auto_lift = round(
            day30_stats.auto_confirm_rate_pct - day1_stats.auto_confirm_rate_pct, 2
        )

    # 4. Opt-in Redacted Parse-Error Counts by Category (ZERO raw snippets)
    err_counts = Counter(str(j.error_code or "other") for j in parse_error_jobs)

    return EvalSummaryResponse(
        generated_at=now_utc,
        window_days=window_days,
        total_transactions=len(tx_rows),
        auto_accepted_count=auto_accepted_count,
        user_corrected_count=corrected_count,
        pending_review_count=pending_review_count,
        implicit_correction_rate_pct=correction_rate_pct,
        auto_accept_precision_pct=auto_accept_precision_pct,
        total_ingest_jobs=len(ingest_jobs),
        template_hits=len(t1_jobs),
        llm_calls=len(t2_jobs),
        template_hit_rate_pct=hit_rate_pct,
        tier1_latency=tier1_lat,
        tier2_latency=tier2_lat,
        total_estimated_cost_usd=total_cost,
        estimated_cost_per_1k_tx_usd=cost_per_1k,
        active_learning_curve=ActiveLearningCurve(
            day1_window=day1_stats,
            day30_window=day30_stats,
            accuracy_lift_pct=acc_lift,
            auto_confirm_lift_pct=auto_lift,
            cohort_span_days=span_days,
        ),
        otp_dropped_count=len(otp_jobs),
        forwarding_verify_intercepted_count=len(verify_jobs),
        parse_error_reports_count=len(parse_error_jobs),
        parse_error_by_category=dict(sorted(err_counts.items())),
    )
