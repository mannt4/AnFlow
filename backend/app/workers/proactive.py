"""Proactive Financial Worker: Ghost Subscription Hunter & Weekly Guilt-Free Digest."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.agent.tools import DeterministicFinancialTools
from app.core.database import DatabaseManager, get_db_manager
from app.db.models import Account, ProactiveAlert, RecurringObligation, User
from app.ledger.fx_service import FxService


class ProactiveAlertSummary(BaseModel):
    id: uuid.UUID
    alert_type: str
    title: str
    body: str
    payload_json: dict[str, Any] = Field(default_factory=dict)
    dedup_key: str | None = None
    is_dismissed: bool = False
    created_at: datetime


class ProactiveCycleSummary(BaseModel):
    user_id: uuid.UUID
    as_of_date: date
    ghost_alerts_created: int
    obligations_discovered: int
    weekly_digest_created: bool
    alerts: list[ProactiveAlertSummary] = Field(default_factory=list)


def _slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")[:48] or "item"


class ProactiveWorkerService:
    """Runs idempotent Ghost Subscription Hunter & Weekly Guilt-Free Digest per tenant."""

    def __init__(
        self,
        *,
        db: DatabaseManager | None = None,
        fx_service: FxService | None = None,
    ) -> None:
        self._db = db or get_db_manager()
        self._fx = fx_service or FxService()
        self._tools = DeterministicFinancialTools(db=self._db, fx_service=self._fx)

    async def run_ghost_subscription_hunter(
        self,
        *,
        user_id: uuid.UUID,
        as_of_date: date | None = None,
    ) -> tuple[list[ProactiveAlertSummary], int]:
        """Detect recurring charges, register unconfirmed obligations & alert <=3d renewals."""
        effective_date = as_of_date or datetime.now(UTC).date()
        detected = await self._tools.detect_recurring_subscriptions(
            user_id=user_id,
            lookback_days=120,
            as_of_date=effective_date,
        )

        created_alerts: list[ProactiveAlertSummary] = []
        discovered_obs = 0

        async with self._db.tenant_session(user_id) as session:
            existing_obs = list(
                (await session.execute(select(RecurringObligation))).scalars().all()
            )
            existing_patterns = {ob.merchant_pattern.lower() for ob in existing_obs}

            for sub in detected.subscriptions:
                merch_low = sub.merchant.lower()

                # Persist newly discovered recurring charge as an unconfirmed agent obligation
                if sub.obligation_id is None and merch_low not in existing_patterns:
                    ob = RecurringObligation(
                        user_id=user_id,
                        name=sub.merchant[:160],
                        merchant_pattern=sub.merchant[:255],
                        amount=sub.average_amount_original,
                        currency=sub.currency,
                        cadence=sub.cadence,
                        next_due_date=sub.predicted_next_due_date,
                        is_confirmed=False,
                        detected_by="agent",
                    )
                    session.add(ob)
                    await session.flush()
                    existing_patterns.add(merch_low)
                    discovered_obs += 1

                # Alert if renewing within 3 days OR unconfirmed ghost subscription candidate
                should_alert = (0 <= sub.days_until_due <= 3) or sub.is_ghost_candidate
                if not should_alert:
                    continue

                dedup_key = (
                    f"ghost:{_slugify(sub.merchant)}:{sub.predicted_next_due_date.isoformat()}"
                )
                if 0 <= sub.days_until_due <= 3:
                    title = (
                        f"Upcoming renewal in {sub.days_until_due}d: {sub.merchant}"
                        if sub.days_until_due > 0
                        else f"Renewing today: {sub.merchant}"
                    )
                else:
                    title = f"Ghost subscription detected: {sub.merchant}"

                body = (
                    f"{sub.merchant} ({sub.average_amount_original} {sub.currency}/{sub.cadence}) "
                    f"is predicted to renew on {sub.predicted_next_due_date.isoformat()}. "
                    "Confirm to include in Safe-to-Spend or cancel if unused."
                )
                payload = {
                    "merchant": sub.merchant,
                    "cadence": sub.cadence,
                    "amount_original": str(sub.average_amount_original),
                    "currency": sub.currency,
                    "amount_base": str(sub.average_amount_base),
                    "predicted_next_due_date": sub.predicted_next_due_date.isoformat(),
                    "days_until_due": sub.days_until_due,
                    "is_confirmed_obligation": sub.is_confirmed_obligation,
                }

                alert = await self._upsert_alert_idempotent(
                    session_user_id=user_id,
                    session=session,
                    alert_type="ghost_subscription",
                    title=title,
                    body=body,
                    payload_json=payload,
                    dedup_key=dedup_key,
                )
                if alert is not None:
                    created_alerts.append(alert)

        return created_alerts, discovered_obs

    async def generate_weekly_digest(
        self,
        *,
        user_id: uuid.UUID,
        as_of_date: date | None = None,
    ) -> ProactiveAlertSummary | None:
        """Generate idempotent Weekly Guilt-Free Digest (Safe-to-Spend, 7d spend, cash prompt)."""
        effective_date = as_of_date or datetime.now(UTC).date()
        week_start = effective_date - timedelta(days=6)
        iso_year, iso_week, _ = effective_date.isocalendar()
        dedup_key = f"weekly_digest:{iso_year}-W{iso_week:02d}"

        sts = await self._tools.calculate_safe_to_spend(user_id=user_id, as_of_date=effective_date)
        breakdown = await self._tools.get_spending_breakdown(
            user_id=user_id,
            start_date=week_start,
            end_date=effective_date,
            group_by="category",
            currency_mode="base",
        )

        # Check for cash accounts not reconciled in >= 7 days for gentle guilt-free prompt
        stale_cash_accounts: list[dict[str, Any]] = []
        cutoff = datetime.combine(
            effective_date - timedelta(days=7), datetime.min.time(), tzinfo=UTC
        )
        async with self._db.tenant_session(user_id) as session:
            cash_accounts = list(
                (await session.execute(select(Account).where(Account.account_type == "cash")))
                .scalars()
                .all()
            )
            for acct in cash_accounts:
                if acct.last_reconciled_at is None or acct.last_reconciled_at < cutoff:
                    stale_cash_accounts.append(
                        {
                            "account_id": str(acct.id),
                            "name": acct.name,
                            "currency": acct.currency,
                            "current_balance": str(acct.current_balance),
                        }
                    )

            top_cats = [
                {
                    "category": b.label,
                    "net_spending": str(b.net_spending),
                    "currency": b.currency,
                    "share_pct": str(b.share_pct),
                }
                for b in breakdown.buckets[:3]
            ]
            reconcile_prompt = (
                f"Gentle check-in: tap Reconcile Cash Balance for "
                f"{', '.join(a['name'] for a in stale_cash_accounts)} to clear small cash drift."
                if stale_cash_accounts
                else "All cash balances are freshly reconciled."
            )

            title = f"Weekly Guilt-Free Digest ({iso_year}-W{iso_week:02d})"
            body = (
                f"Last 7 days net spending: {breakdown.total_net_spending_base} "
                f"{sts.base_currency} ({breakdown.transaction_count} transactions). "
                f"Safe-to-Spend reset: {sts.safe_to_spend_daily} {sts.base_currency}/day "
                f"({sts.safe_to_spend_weekly} {sts.base_currency}/week for the remaining "
                f"{sts.days_remaining} days). {reconcile_prompt}"
            )
            payload = {
                "iso_week": f"{iso_year}-W{iso_week:02d}",
                "week_start": week_start.isoformat(),
                "week_end": effective_date.isoformat(),
                "base_currency": sts.base_currency,
                "weekly_net_spending_base": str(breakdown.total_net_spending_base),
                "weekly_transaction_count": breakdown.transaction_count,
                "top_categories": top_cats,
                "safe_to_spend_total": str(sts.safe_to_spend_total),
                "safe_to_spend_daily": str(sts.safe_to_spend_daily),
                "safe_to_spend_weekly": str(sts.safe_to_spend_weekly),
                "days_remaining": sts.days_remaining,
                "stale_cash_accounts": stale_cash_accounts,
                "reconcile_prompt": reconcile_prompt,
            }

            return await self._upsert_alert_idempotent(
                session_user_id=user_id,
                session=session,
                alert_type="weekly_digest",
                title=title,
                body=body,
                payload_json=payload,
                dedup_key=dedup_key,
            )

    async def run_proactive_cycle_for_user(
        self,
        *,
        user_id: uuid.UUID,
        as_of_date: date | None = None,
    ) -> ProactiveCycleSummary:
        effective_date = as_of_date or datetime.now(UTC).date()
        ghost_alerts, discovered_obs = await self.run_ghost_subscription_hunter(
            user_id=user_id, as_of_date=effective_date
        )
        digest = await self.generate_weekly_digest(user_id=user_id, as_of_date=effective_date)
        all_created = list(ghost_alerts)
        if digest is not None:
            all_created.append(digest)
        return ProactiveCycleSummary(
            user_id=user_id,
            as_of_date=effective_date,
            ghost_alerts_created=len(ghost_alerts),
            obligations_discovered=discovered_obs,
            weekly_digest_created=digest is not None,
            alerts=all_created,
        )

    async def run_proactive_cycle_for_all_users(
        self,
        *,
        as_of_date: date | None = None,
    ) -> list[ProactiveCycleSummary]:
        async with self._db.admin_session() as session:
            user_ids = list((await session.execute(select(User.id))).scalars().all())
        summaries: list[ProactiveCycleSummary] = []
        for uid in user_ids:
            summaries.append(
                await self.run_proactive_cycle_for_user(user_id=uid, as_of_date=as_of_date)
            )
        return summaries

    @staticmethod
    async def _upsert_alert_idempotent(
        *,
        session_user_id: uuid.UUID,
        session: Any,
        alert_type: str,
        title: str,
        body: str,
        payload_json: dict[str, Any],
        dedup_key: str,
    ) -> ProactiveAlertSummary | None:
        stmt = (
            pg_insert(ProactiveAlert)
            .values(
                user_id=session_user_id,
                alert_type=alert_type,
                title=title[:200],
                body=body,
                payload_json=payload_json,
                dedup_key=dedup_key[:128],
            )
            .on_conflict_do_nothing(
                index_elements=["user_id", "dedup_key"],
                index_where=ProactiveAlert.dedup_key.is_not(None),
            )
            .returning(ProactiveAlert)
        )
        row = (await session.execute(stmt)).scalar_one_or_none()
        if row is None:
            return None
        return ProactiveAlertSummary(
            id=row.id,
            alert_type=row.alert_type,
            title=row.title,
            body=row.body,
            payload_json=dict(row.payload_json or {}),
            dedup_key=row.dedup_key,
            is_dismissed=row.is_dismissed,
            created_at=row.created_at,
        )
