"""Tests for Milestone 3.5 Quick Onboarding endpoint and Sandbox onboarding flags."""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import delete

from app.core.database import DatabaseManager
from app.db.models import User


@pytest.mark.asyncio
async def test_new_user_starts_unonboarded_and_completes_jpy_snapshot(
    api_client: AsyncClient,
    db_manager: DatabaseManager,
) -> None:
    """Freshly registered user gets onboarding_completed=False and saves 2 wallets + bills."""
    unique_email = f"beta.jp.{uuid.uuid4().hex[:8]}@anflow.local"
    auth_resp = await api_client.post(
        "/api/v1/auth/dev-token",
        json={
            "email": unique_email,
            "display_name": "Kenji Beta",
            "base_currency": "JPY",
            "timezone": "Asia/Tokyo",
        },
    )
    assert auth_resp.status_code == 200
    auth_data = auth_resp.json()
    uid = uuid.UUID(auth_data["user"]["id"])
    headers = {"Authorization": f"Bearer {auth_data['access_token']}"}

    try:
        assert auth_data["user"]["settings_json"].get("onboarding_completed") is False

        # Complete onboarding with JPY + 2 starter wallets + fixed bills + savings goal
        ob_resp = await api_client.post(
            "/api/v1/auth/onboarding",
            headers=headers,
            json={
                "base_currency": "JPY",
                "timezone": "Asia/Tokyo",
                "accounts": [
                    {
                        "name": "MUFG",
                        "institution": "MUFG",
                        "currency": "JPY",
                        "account_type": "bank",
                        "opening_balance": "200000",
                    },
                    {
                        "name": "PayPay",
                        "institution": "PayPay",
                        "currency": "JPY",
                        "account_type": "e_wallet",
                        "opening_balance": "25000",
                    },
                ],
                "monthly_fixed_bills": "85000",
                "monthly_savings_target": "40000",
                "onboarding_completed": True,
            },
        )
        assert ob_resp.status_code == 200
        body = ob_resp.json()

        assert body["user"]["base_currency"] == "JPY"
        assert body["user"]["timezone"] == "Asia/Tokyo"
        assert body["user"]["settings_json"]["onboarding_completed"] is True
        assert len(body["accounts"]) == 2
        assert body["recurring_obligation"] is not None
        assert Decimal(body["recurring_obligation"]["amount"]) == Decimal("85000.0000")

        sts = body["safe_to_spend"]
        assert Decimal(sts["liquid_balance_base"]) == Decimal("225000.0000")
        assert Decimal(sts["upcoming_obligations_base"]) == Decimal("85000.0000")
        assert Decimal(sts["monthly_savings_target_base"]) == Decimal("40000.0000")
        assert Decimal(sts["safe_to_spend_total"]) == Decimal("100000.0000")
        assert Decimal(sts["safe_to_spend_daily"]) > Decimal("0")

        # Idempotent re-submission updates instead of duplicating accounts/obligations
        ob_resp_2 = await api_client.post(
            "/api/v1/auth/onboarding",
            headers=headers,
            json={
                "base_currency": "JPY",
                "timezone": "Asia/Tokyo",
                "accounts": [
                    {
                        "name": "MUFG",
                        "institution": "MUFG",
                        "currency": "JPY",
                        "account_type": "bank",
                        "opening_balance": "210000",
                    },
                ],
                "monthly_fixed_bills": "80000",
                "monthly_savings_target": "30000",
                "onboarding_completed": True,
            },
        )
        assert ob_resp_2.status_code == 200
        body2 = ob_resp_2.json()
        assert len(body2["accounts"]) == 2
        assert Decimal(body2["safe_to_spend"]["liquid_balance_base"]) == Decimal("235000.0000")
        assert Decimal(body2["safe_to_spend"]["upcoming_obligations_base"]) == Decimal("80000.0000")
        assert Decimal(body2["safe_to_spend"]["safe_to_spend_total"]) == Decimal("125000.0000")
    finally:
        async with db_manager.admin_session() as session:
            await session.execute(delete(User).where(User.id == uid))


@pytest.mark.asyncio
async def test_onboarding_skip_step2_with_vnd_defaults_and_zero_savings(
    api_client: AsyncClient,
    db_manager: DatabaseManager,
) -> None:
    """User selecting VND and skipping Step 2 gets Asia/Ho_Chi_Minh & clean 0 Safe-to-Spend."""
    unique_email = f"beta.vn.{uuid.uuid4().hex[:8]}@anflow.local"
    auth_resp = await api_client.post(
        "/api/v1/auth/dev-token",
        json={"email": unique_email, "display_name": "Lan Beta"},
    )
    assert auth_resp.status_code == 200
    uid = uuid.UUID(auth_resp.json()["user"]["id"])
    headers = {"Authorization": f"Bearer {auth_resp.json()['access_token']}"}

    try:
        ob_resp = await api_client.post(
            "/api/v1/auth/onboarding",
            headers=headers,
            json={
                "base_currency": "VND",
                "accounts": [],
                "monthly_savings_target": "0",
                "onboarding_completed": True,
            },
        )
        assert ob_resp.status_code == 200
        body = ob_resp.json()
        assert body["user"]["base_currency"] == "VND"
        assert body["user"]["timezone"] == "Asia/Ho_Chi_Minh"
        assert body["user"]["settings_json"]["onboarding_completed"] is True
        assert body["accounts"] == []
        assert body["recurring_obligation"] is None
        assert Decimal(body["safe_to_spend"]["liquid_balance_base"]) == Decimal("0.0000")
        assert Decimal(body["safe_to_spend"]["safe_to_spend_total"]) == Decimal("0.0000")

        # PATCH /api/v1/auth/me can also explicitly toggle onboarding_completed
        patch_resp = await api_client.patch(
            "/api/v1/auth/me",
            headers=headers,
            json={"onboarding_completed": False},
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["settings_json"]["onboarding_completed"] is False
    finally:
        async with db_manager.admin_session() as session:
            await session.execute(delete(User).where(User.id == uid))


@pytest.mark.asyncio
async def test_sandbox_users_auto_complete_onboarding(
    api_client: AsyncClient,
    db_manager: DatabaseManager,
) -> None:
    """Both Recruiter Sandbox endpoints automatically set onboarding_completed=True."""
    resp1 = await api_client.post("/api/v1/sandbox/start")
    assert resp1.status_code == 200
    uid1 = uuid.UUID(resp1.json()["user"]["id"])

    resp2 = await api_client.post("/api/v1/auth/sandbox")
    assert resp2.status_code == 200
    uid2 = uuid.UUID(resp2.json()["user"]["id"])

    try:
        assert resp1.json()["user"]["settings_json"].get("onboarding_completed") is True
        assert resp2.json()["user"]["settings_json"].get("onboarding_completed") is True
    finally:
        async with db_manager.admin_session() as session:
            await session.execute(delete(User).where(User.id.in_([uid1, uid2])))


@pytest.mark.asyncio
async def test_onboarding_cross_border_accounts_and_invalid_timezone(
    api_client: AsyncClient,
    db_manager: DatabaseManager,
) -> None:
    """Multi-currency starter wallets convert cleanly into Safe-to-Spend; bad TZ returns 422."""
    unique_email = f"beta.xborder.{uuid.uuid4().hex[:8]}@anflow.local"
    auth_resp = await api_client.post(
        "/api/v1/auth/dev-token",
        json={"email": unique_email, "display_name": "Cross Border User"},
    )
    assert auth_resp.status_code == 200
    uid = uuid.UUID(auth_resp.json()["user"]["id"])
    headers = {"Authorization": f"Bearer {auth_resp.json()['access_token']}"}

    try:
        bad_tz = await api_client.post(
            "/api/v1/auth/onboarding",
            headers=headers,
            json={"base_currency": "JPY", "timezone": "Mars/Olympus"},
        )
        assert bad_tz.status_code == 422

        ob_resp = await api_client.post(
            "/api/v1/auth/onboarding",
            headers=headers,
            json={
                "base_currency": "JPY",
                "timezone": "Asia/Tokyo",
                "accounts": [
                    {
                        "name": "MUFG",
                        "currency": "JPY",
                        "account_type": "bank",
                        "opening_balance": "100000",
                    },
                    {
                        "name": "VCB",
                        "currency": "VND",
                        "account_type": "bank",
                        "opening_balance": "16800000",
                    },
                ],
                "onboarding_completed": True,
            },
        )
        assert ob_resp.status_code == 200
        sts = ob_resp.json()["safe_to_spend"]
        # 100,000 JPY + 16,800,000 VND (~100,000 JPY) > 150,000 JPY
        assert Decimal(sts["liquid_balance_base"]) > Decimal("150000")
        assert len(sts["accounts"]) == 2
    finally:
        async with db_manager.admin_session() as session:
            await session.execute(delete(User).where(User.id == uid))
