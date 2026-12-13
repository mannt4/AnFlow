"""Milestone 4.6 tests: Guest Auth, AI Onboarding Profiler, Staged Import, Paycheck-Cycle STS."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, update

from app.api.ingest import get_ingestion_service
from app.core.auth import create_access_token
from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager, get_db_manager
from app.core.rate_limit import guest_session_limiter, onboarding_analyze_limiter
from app.db.models import (
    Account,
    Category,
    CategoryMemory,
    IngestJob,
    RecurringObligation,
    Transaction,
    User,
)
from app.ingestion.service import IngestionService
from app.ledger.fx_service import FxService
from app.ledger.safe_to_spend import SafeToSpendCalculator
from app.llm.gateway import LLMGateway, get_llm_gateway
from app.main import create_app
from app.workers.scheduler import BackgroundWorkerRunner


def _make_shift_jis_mufg_csv() -> bytes:
    """Build a realistic 65-day Japanese MUFG bank CSV encoded in Shift-JIS (cp932)."""
    csv_text = (
        "日付,摘要,摘要内容,支払い金額,預かり金額,差引残高\n"
        "2026/01/25,給与,TOKYO TECH CORP SALARY,,280000,320000\n"
        "2026/01/27,振込,SUUMO RENT TOKYO 090-1234-5678,70000,,250000\n"
        "2026/01/28,口座振替,IIJMIO MOBILE,1800,,248200\n"
        "2026/02/02,デビット,ICHIRAN RAMEN SHIBUYA,1200,,247000\n"
        "2026/02/08,デビット,AEON SUPERMARKET MEGURO,4800,,242200\n"
        "2026/02/15,デビット,7-ELEVEN SHIBUYA,680,,241520\n"
        "2026/02/25,給与,TOKYO TECH CORP SALARY,,280000,521520\n"
        "2026/02/27,振込,SUUMO RENT TOKYO 口座番号:12345678,70000,,451520\n"
        "2026/02/28,口座振替,IIJMIO MOBILE,1800,,449720\n"
        "2026/03/05,デビット,STARBUCKS SHIBUYA,850,,448870\n"
        "2026/03/10,デビット,MATSUYA SHINJUKU,950,,447920\n"
        "2026/03/15,賞与,TOKYO TECH BONUS,,500000,947920\n"
        "2026/03/25,給与,TOKYO TECH CORP SALARY,,280000,1227920\n"
        "2026/03/27,振込,SUUMO RENT TOKYO,70000,,1157920\n"
        "2026/03/28,口座振替,IIJMIO MOBILE,1800,,1156120\n"
        "2026/03/31,デビット,ICHIRAN RAMEN SHIBUYA,1350,,1154770\n"
    )
    return csv_text.encode("cp932")


def _make_short_window_paypay_csv() -> bytes:
    """Build a 5-day PayPay CSV statement with NO salary row."""
    csv_text = (
        "Date & Time,Amount Outgoing (Yen),Amount Incoming (Yen),"
        "Transaction Details,Business Name,Method\n"
        "2026/04/01 12:10:00,680,,Payment,7-Eleven Shibuya,PayPay Balance\n"
        "2026/04/02 19:00:00,1200,,Payment,Ichiran Ramen Shibuya,PayPay Balance\n"
        "2026/04/03 12:30:00,950,,Payment,Matsuya Shinjuku,PayPay Balance\n"
        "2026/04/04 18:15:00,2400,,Payment,AEON Supermarket,PayPay Balance\n"
        "2026/04/05 13:05:00,850,,Payment,Starbucks Shibuya,PayPay Balance\n"
    )
    return csv_text.encode("utf-8-sig")


@pytest.mark.asyncio
async def test_guest_session_rls_isolation_claim_email_and_409_conflict(
    api_client: AsyncClient,
    db_manager: DatabaseManager,
    two_test_users: tuple[User, User],
) -> None:
    """Verify /auth/guest RLS isolation, claim_email upgrade, and 409 conflict handling."""
    existing_user, _ = two_test_users
    created_ids: list[uuid.UUID] = []

    try:
        # 1. Provision two isolated guest sessions
        g1_resp = await api_client.post("/api/v1/auth/guest")
        assert g1_resp.status_code == 200
        g1 = g1_resp.json()
        g1_id = uuid.UUID(g1["user"]["id"])
        created_ids.append(g1_id)
        assert g1["mode"] == "user"
        assert g1["user"]["email"].endswith("@guest.anflow.local")
        assert g1["user"]["settings_json"]["is_guest"] is True
        assert g1["user"]["settings_json"]["onboarding_completed"] is False

        g2_resp = await api_client.post("/api/v1/auth/guest")
        assert g2_resp.status_code == 200
        g2 = g2_resp.json()
        g2_id = uuid.UUID(g2["user"]["id"])
        created_ids.append(g2_id)

        g1_headers = {"Authorization": f"Bearer {g1['access_token']}"}
        g2_headers = {"Authorization": f"Bearer {g2['access_token']}"}

        # 2. RLS Isolation: Guest 1 creates an account; Guest 2 sees 0 accounts
        acct_resp = await api_client.post(
            "/api/v1/accounts",
            headers=g1_headers,
            json={
                "name": "Guest1 Wallet",
                "institution": "PayPay",
                "currency": "JPY",
                "account_type": "e_wallet",
                "current_balance": "15000",
            },
        )
        assert acct_resp.status_code == 201

        g2_accts = await api_client.get("/api/v1/accounts", headers=g2_headers)
        assert g2_accts.status_code == 200
        assert g2_accts.json() == []

        # 3. Duplicate email claim -> HTTP 409 with structured code="email_already_exists"
        conflict_resp = await api_client.post(
            "/api/v1/auth/claim-email",
            headers=g1_headers,
            json={"email": existing_user.email},
        )
        assert conflict_resp.status_code == 409
        conflict_body = conflict_resp.json()
        assert conflict_body["code"] == "email_already_exists"
        assert "detail" in conflict_body

        # Same 409 behavior via POST /api/v1/auth/onboarding with claim_email
        ob_conflict = await api_client.post(
            "/api/v1/auth/onboarding",
            headers=g1_headers,
            json={
                "base_currency": "JPY",
                "claim_email": existing_user.email,
                "onboarding_completed": True,
            },
        )
        assert ob_conflict.status_code == 409
        assert ob_conflict.json()["code"] == "email_already_exists"

        # 4. Claiming an unused email upgrades guest in-place and returns fresh JWT
        fresh_email = f"claimed.{uuid.uuid4().hex[:8]}@example.test"
        claim_ok = await api_client.post(
            "/api/v1/auth/onboarding",
            headers=g1_headers,
            json={
                "base_currency": "JPY",
                "cycle_start_day": 25,
                "monthly_income": "280000",
                "monthly_savings_target": "40000",
                "claim_email": fresh_email,
                "onboarding_completed": True,
            },
        )
        assert claim_ok.status_code == 200
        body = claim_ok.json()
        assert body["user"]["email"] == fresh_email
        assert body["user"]["settings_json"]["is_guest"] is False
        assert body["access_token"] is not None

        # Verify fresh JWT works against /auth/me
        me_resp = await api_client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {body['access_token']}"},
        )
        assert me_resp.status_code == 200
        assert me_resp.json()["email"] == fresh_email
    finally:
        if created_ids:
            async with db_manager.admin_session() as session:
                await session.execute(delete(User).where(User.id.in_(created_ids)))


@pytest.mark.asyncio
async def test_guest_rate_limiting_and_stale_guest_cleanup(
    db_manager: DatabaseManager,
    llm_gateway: LLMGateway,
) -> None:
    """Verify IP rate limit (429), guest analyze rate limit (429), and 7-day stale guest purge."""
    limited_settings = Settings(
        app_env="test",
        llm_mode="mock",
        rate_limit_enabled=True,
        guest_rate_limit_per_hour=2,
        onboarding_analyze_rate_limit_per_guest=2,
    )
    app = create_app()
    service = IngestionService(db=db_manager, gateway=llm_gateway, settings=limited_settings)
    app.dependency_overrides[get_settings] = lambda: limited_settings
    app.dependency_overrides[get_db_manager] = lambda: db_manager
    app.dependency_overrides[get_llm_gateway] = lambda: llm_gateway
    app.dependency_overrides[get_ingestion_service] = lambda: service

    guest_session_limiter.reset()
    onboarding_analyze_limiter.reset()
    created_ids: list[uuid.UUID] = []

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            ip_headers = {"X-Forwarded-For": "203.0.113.42"}
            r1 = await client.post("/api/v1/auth/guest", headers=ip_headers)
            r2 = await client.post("/api/v1/auth/guest", headers=ip_headers)
            r3 = await client.post("/api/v1/auth/guest", headers=ip_headers)
            assert r1.status_code == 200
            assert r2.status_code == 200
            assert r3.status_code == 429
            assert "Retry-After" in r3.headers

            uid1 = uuid.UUID(r1.json()["user"]["id"])
            uid2 = uuid.UUID(r2.json()["user"]["id"])
            created_ids.extend([uid1, uid2])

            # Per-guest analyze rate limit (max 2 -> 3rd returns 429)
            g1_auth = {"Authorization": f"Bearer {r1.json()['access_token']}"}
            a1 = await client.post(
                "/api/v1/onboarding/analyze",
                headers=g1_auth,
                data={"bio_text": "Ở Tokyo lương ngày 25 khoảng 28 man", "lang": "vi"},
            )
            a2 = await client.post(
                "/api/v1/onboarding/analyze",
                headers=g1_auth,
                data={"bio_text": "Ở Tokyo lương ngày 25 khoảng 28 man", "lang": "vi"},
            )
            a3 = await client.post(
                "/api/v1/onboarding/analyze",
                headers=g1_auth,
                data={"bio_text": "Ở Tokyo lương ngày 25 khoảng 28 man", "lang": "vi"},
            )
            assert a1.status_code == 200
            assert a2.status_code == 200
            assert a3.status_code == 429

        # Stale guest cleanup: backdate uid1 by 9 days (unclaimed guest -> purged),
        # keep uid2 fresh (1 day -> preserved), plus create a claimed old user (preserved!)
        claimed_old = User(
            id=uuid.uuid4(),
            email=f"old.claimed.{uuid.uuid4().hex[:8]}@example.test",
            display_name="Old Claimed",
            base_currency="JPY",
            timezone="Asia/Tokyo",
            ingest_alias_token=f"u_clm_{uuid.uuid4().hex[:8]}",
            settings_json={"is_guest": False, "onboarding_completed": True},
        )
        created_ids.append(claimed_old.id)
        stale_ts = datetime.now(UTC) - timedelta(days=9)
        async with db_manager.admin_session() as session:
            session.add(claimed_old)
            await session.flush()
            await session.execute(
                update(User).where(User.id.in_([uid1, claimed_old.id])).values(created_at=stale_ts)
            )

        runner = BackgroundWorkerRunner(db=db_manager, settings=limited_settings)
        purged = await runner.cleanup_stale_guests(max_age_days=7)
        assert purged >= 1

        async with db_manager.admin_session() as session:
            remaining = set(
                (await session.execute(select(User.id).where(User.id.in_(created_ids))))
                .scalars()
                .all()
            )
            assert uid1 not in remaining  # stale unclaimed guest purged
            assert uid2 in remaining  # fresh guest kept
            assert claimed_old.id in remaining  # old claimed user kept
    finally:
        guest_session_limiter.reset()
        onboarding_analyze_limiter.reset()
        if created_ids:
            async with db_manager.admin_session() as session:
                await session.execute(delete(User).where(User.id.in_(created_ids)))


@pytest.mark.asyncio
async def test_onboarding_analyze_shift_jis_csv_short_window_bio_and_partial_failure(
    api_client: AsyncClient,
    llm_gateway: LLMGateway,
    db_manager: DatabaseManager,
) -> None:
    """Verify Shift-JIS CSV >=21d, 5-day short-window gate, VN/JP bio, and partial fail + PII."""
    g_resp = await api_client.post("/api/v1/auth/guest")
    assert g_resp.status_code == 200
    uid = uuid.UUID(g_resp.json()["user"]["id"])
    headers = {"Authorization": f"Bearer {g_resp.json()['access_token']}"}

    try:
        # (a) Shift-JIS Japanese MUFG CSV (>= 21 days -> detected payday 25, median salary 280k,
        #     immune to 500k one-off bonus, ending balance extracted, PII scrubbed!)
        llm_gateway.tracer.clear_local_spans()
        csv_bytes = _make_shift_jis_mufg_csv()
        r_csv = await api_client.post(
            "/api/v1/onboarding/analyze",
            headers=headers,
            files=[("files", ("mufg_statement_2026.csv", csv_bytes, "text/csv"))],
            data={"lang": "vi"},
        )
        assert r_csv.status_code == 200
        d_csv = r_csv.json()
        assert d_csv["primary_currency"] == "JPY"
        assert d_csv["timezone"] == "Asia/Tokyo"
        assert d_csv["observed_span_days"] >= 60
        assert d_csv["cycle_start_day"] == 25
        assert d_csv["payday_status"] == "detected"
        assert d_csv["income_status"] == "detected"
        assert Decimal(d_csv["monthly_income"]) == Decimal("280000.0000")
        assert d_csv["transactions_count"] == 16
        assert len(d_csv["sample_transactions"]) == 5  # never round-tripping full batch
        assert d_csv["files_processed"] == 1
        assert d_csv["files_succeeded"] == 1
        assert d_csv["files_failed"] == 0
        assert "MUFG" in d_csv["supports_email_autoforward_banks"]

        # Ending balance extracted from MUFG CSV
        mufg_acct = next(a for a in d_csv["detected_accounts"] if a["institution"] == "MUFG")
        assert Decimal(mufg_acct["balance"]) == Decimal("1154770.0000")

        # Recurring fixed bills detected (Rent 70,000 + IIJmio 1,800)
        ob_amounts = sorted(Decimal(o["amount"]) for o in d_csv["detected_obligations"])
        assert Decimal("70000.0000") in ob_amounts
        assert Decimal("1800.0000") in ob_amounts

        # Monthly average insights allowed because observed_span_days >= 21
        assert len(d_csv["insights"]) >= 1
        assert any("/tháng" in ins["text_vi"] for ins in d_csv["insights"])

        # Zero PII leakage in response & DB staging & Langfuse spans
        dumped_csv_resp = json.dumps(d_csv)
        assert "090-1234-5678" not in dumped_csv_resp
        assert "12345678" not in dumped_csv_resp
        spans = [s for s in llm_gateway.tracer.local_spans if s.span_name == "onboarding_analyze"]
        assert len(spans) >= 1
        assert spans[-1].metadata["files_count"] == 1
        assert spans[-1].metadata["observed_span_days"] >= 60

        # (b) 5-day short-window PayPay CSV -> STRICT anti-hallucination gate!
        short_csv = _make_short_window_paypay_csv()
        r_short = await api_client.post(
            "/api/v1/onboarding/analyze",
            headers=headers,
            files=[("files", ("paypay_5days.csv", short_csv, "text/csv"))],
            data={"lang": "vi"},
        )
        assert r_short.status_code == 200
        d_short = r_short.json()
        assert d_short["observed_span_days"] == 5
        assert d_short["income_status"] == "needs_input"
        assert d_short["payday_status"] == "needs_input"
        assert d_short["monthly_income"] is None
        assert len(d_short["insights"]) >= 1
        for ins in d_short["insights"]:
            assert ins["window_type"] == "observed_window"
            assert "/tháng" not in ins["text_vi"]
            assert "/mo" not in ins["text_en"]
            assert "5 ngày" in ins["text_vi"]
        # PayPay wallet is NOT an email-autoforward bank
        assert "PayPay" not in d_short["supports_email_autoforward_banks"]

        # (c) Natural-language VN/JP cross-border bio -> exact Decimal extraction + 3 presets
        bio_jp_vn = (
            "Lương ngày 25 khoảng 28 man, nhà 7 man, gửi mẹ 5 triệu, "
            "dùng MUFG và PayPay, sđt 090-9988-7766"
        )
        r_bio = await api_client.post(
            "/api/v1/onboarding/analyze",
            headers=headers,
            data={"bio_text": bio_jp_vn, "lang": "vi"},
        )
        assert r_bio.status_code == 200
        d_bio = r_bio.json()
        assert d_bio["primary_currency"] == "JPY"
        assert d_bio["timezone"] == "Asia/Tokyo"
        assert d_bio["cycle_start_day"] == 25
        assert d_bio["payday_status"] == "detected"
        assert d_bio["income_status"] == "detected"
        assert Decimal(d_bio["monthly_income"]) == Decimal("280000.0000")
        insts = {a["institution"] for a in d_bio["detected_accounts"]}
        assert {"MUFG", "PayPay"}.issubset(insts)
        assert d_bio["supports_email_autoforward_banks"] == ["MUFG"]
        ob_by_ccy = {(o["currency"], Decimal(o["amount"])) for o in d_bio["detected_obligations"]}
        assert ("JPY", Decimal("70000.0000")) in ob_by_ccy
        assert ("VND", Decimal("5000000.0000")) in ob_by_ccy
        # 3 calibrated savings presets (10% / 20% / 30%)
        assert [p["key"] for p in d_bio["savings_presets"]] == ["relaxed", "balanced", "ambitious"]
        assert Decimal(d_bio["savings_presets"][0]["monthly_savings_target"]) < Decimal(
            d_bio["savings_presets"][1]["monthly_savings_target"]
        ) < Decimal(d_bio["savings_presets"][2]["monthly_savings_target"])
        assert "090-9988-7766" not in json.dumps(d_bio)

        # Also verify Vietnam-only bio returns VND, payday 5, and empty email autoforward JP list
        r_vn = await api_client.post(
            "/api/v1/onboarding/analyze",
            headers=headers,
            data={
                "bio_text": (
                    "Ở Việt Nam · lương mùng 5 khoảng 18 triệu · "
                    "tiền trọ 4 triệu · dùng VCB và MoMo"
                ),
                "lang": "vi",
            },
        )
        assert r_vn.status_code == 200
        d_vn = r_vn.json()
        assert d_vn["primary_currency"] == "VND"
        assert d_vn["timezone"] == "Asia/Ho_Chi_Minh"
        assert d_vn["cycle_start_day"] == 5
        assert Decimal(d_vn["monthly_income"]) == Decimal("18000000.0000")
        assert d_vn["supports_email_autoforward_banks"] == []

        # (d) Partial-failure multi-file upload (valid CSV + corrupted file -> 200 + warning!)
        r_partial = await api_client.post(
            "/api/v1/onboarding/analyze",
            headers=headers,
            files=[
                ("files", ("mufg_valid.csv", csv_bytes, "text/csv")),
                ("files", ("blurry_corrupted.png", b"NOT_A_PNG_CORRUPT", "image/png")),
            ],
            data={"lang": "vi"},
        )
        assert r_partial.status_code == 200
        d_partial = r_partial.json()
        assert d_partial["files_processed"] == 2
        assert d_partial["files_succeeded"] == 1
        assert d_partial["files_failed"] == 1
        assert d_partial["transactions_count"] == 16
        assert len(d_partial["warnings"]) >= 1
        assert "1/2" in d_partial["warnings"][0]
    finally:
        async with db_manager.admin_session() as session:
            await session.execute(delete(User).where(User.id == uid))


@pytest.mark.asyncio
async def test_staged_analysis_rls_isolation_import_and_purge(
    api_client: AsyncClient,
    test_settings: Settings,
    db_manager: DatabaseManager,
    two_test_users: tuple[User, User],
) -> None:
    """Verify User B cannot import User A's analysis_id, and staged payload purges cleanly."""
    user_a, user_b = two_test_users
    tok_a, _ = create_access_token(user_id=user_a.id, email=user_a.email, settings=test_settings)
    tok_b, _ = create_access_token(user_id=user_b.id, email=user_b.email, settings=test_settings)
    hdr_a = {"Authorization": f"Bearer {tok_a}"}
    hdr_b = {"Authorization": f"Bearer {tok_b}"}

    csv_bytes = _make_shift_jis_mufg_csv()

    # 1. User A analyzes CSV -> server stages 16 sanitized rows under User A's RLS
    a_resp = await api_client.post(
        "/api/v1/onboarding/analyze",
        headers=hdr_a,
        files=[("files", ("mufg_user_a.csv", csv_bytes, "text/csv"))],
    )
    assert a_resp.status_code == 200
    analysis_id_a = uuid.UUID(a_resp.json()["analysis_id"])

    # 2. Tenant Isolation Attack: User B attempts to complete onboarding with User A's analysis_id
    attack_resp = await api_client.post(
        "/api/v1/auth/onboarding",
        headers=hdr_b,
        json={
            "base_currency": "JPY",
            "analysis_id": str(analysis_id_a),
            "import_transactions": True,
            "onboarding_completed": True,
        },
    )
    assert attack_resp.status_code == 404

    # Verify User B received ZERO transactions
    async with db_manager.readonly_tenant_session(user_b.id) as ro_b:
        b_txs = (await ro_b.execute(select(Transaction))).scalars().all()
        assert len(b_txs) == 0

    # 3. User A confirms with import_transactions=True -> imports, seeds memory, purges blob
    confirm_a = await api_client.post(
        "/api/v1/auth/onboarding",
        headers=hdr_a,
        json={
            "base_currency": "JPY",
            "timezone": "Asia/Tokyo",
            "cycle_start_day": 25,
            "monthly_income": "280000",
            "monthly_savings_target": "40000",
            "accounts": [
                {
                    "name": "MUFG",
                    "institution": "MUFG",
                    "currency": "JPY",
                    "account_type": "bank",
                    "opening_balance": "300000",
                }
            ],
            "obligations": [
                {
                    "name": "Tokyo Rent",
                    "amount": "70000",
                    "currency": "JPY",
                    "due_day": 27,
                    "enabled": True,
                    "merchant_pattern": "SUUMO RENT TOKYO",
                }
            ],
            "analysis_id": str(analysis_id_a),
            "import_transactions": True,
            "onboarding_completed": True,
        },
    )
    assert confirm_a.status_code == 200
    c_body = confirm_a.json()
    assert c_body["imported_transactions_count"] == 16
    assert c_body["safe_to_spend"]["budget_mode"] == "paycheck_cycle"

    async with db_manager.readonly_tenant_session(user_a.id) as ro_a:
        a_txs = (await ro_a.execute(select(Transaction))).scalars().all()
        assert len(a_txs) == 16
        # Verify PII never landed in persisted transactions
        for tx in a_txs:
            assert "090-1234-5678" not in tx.merchant_raw_sanitized
            assert "12345678" not in tx.merchant_raw_sanitized

        # Verify pgvector category_memory was seeded for Day-1 active learning
        mems = (await ro_a.execute(select(CategoryMemory))).scalars().all()
        assert len(mems) >= 1

        # Verify staged transaction blob was immediately purged from ingest_jobs
        job_a = (
            await ro_a.execute(select(IngestJob).where(IngestJob.id == analysis_id_a))
        ).scalar_one()
        assert job_a.payload_json.get("purged") is True
        assert "staged_transactions" not in job_a.payload_json

    # 4. User B analyzes CSV & opts OUT (`import_transactions=False`) -> 0 tx imported, blob purged!
    b_resp = await api_client.post(
        "/api/v1/onboarding/analyze",
        headers=hdr_b,
        files=[("files", ("mufg_user_b.csv", csv_bytes, "text/csv"))],
    )
    assert b_resp.status_code == 200
    analysis_id_b = uuid.UUID(b_resp.json()["analysis_id"])

    confirm_b = await api_client.post(
        "/api/v1/auth/onboarding",
        headers=hdr_b,
        json={
            "base_currency": "JPY",
            "cycle_start_day": 25,
            "monthly_income": "280000",
            "analysis_id": str(analysis_id_b),
            "import_transactions": False,
            "onboarding_completed": True,
        },
    )
    assert confirm_b.status_code == 200
    assert confirm_b.json()["imported_transactions_count"] == 0

    async with db_manager.readonly_tenant_session(user_b.id) as ro_b:
        b_txs = (await ro_b.execute(select(Transaction))).scalars().all()
        assert len(b_txs) == 0
        job_b = (
            await ro_b.execute(select(IngestJob).where(IngestJob.id == analysis_id_b))
        ).scalar_one()
        assert job_b.payload_json.get("purged") is True
        assert "staged_transactions" not in job_b.payload_json


@pytest.mark.asyncio
async def test_paycheck_cycle_safe_to_spend_no_double_count_and_cash_buffer_warning(
    api_client: AsyncClient,
    test_settings: Settings,
    db_manager: DatabaseManager,
    two_test_users: tuple[User, User],
) -> None:
    """Verify exact Decimal Paycheck-Cycle STS math, payday-25 bounds, no double-count & warning."""
    user_a, _ = two_test_users
    token, _ = create_access_token(user_id=user_a.id, email=user_a.email, settings=test_settings)
    headers = {"Authorization": f"Bearer {token}"}
    calc = SafeToSpendCalculator(fx_service=FxService(settings=test_settings))

    # Payday = 25, as_of = 2026-04-05 -> cycle [2026-03-25, 2026-04-24], 20 days remaining!
    as_of = date(2026, 4, 5)

    # Configure paycheck_cycle via PATCH /api/v1/auth/me
    patch_resp = await api_client.patch(
        "/api/v1/auth/me",
        headers=headers,
        json={
            "cycle_start_day": 25,
            "monthly_income": "280000",
            "monthly_savings_target": "40000",
            "budget_mode": "paycheck_cycle",
        },
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["settings_json"]["budget_mode"] == "paycheck_cycle"

    async with db_manager.tenant_session(user_a.id) as session:
        # Liquid account with 500,000 JPY (savings must NOT inflate Safe-to-Spend!)
        mufg = Account(
            user_id=user_a.id,
            name="MUFG Checking",
            institution="MUFG",
            currency="JPY",
            account_type="bank",
            current_balance=Decimal("500000.0000"),
        )
        session.add(mufg)
        await session.flush()
        mufg_id = mufg.id

        # Confirmed monthly fixed obligations: Rent 70,000 + Phone 2,000 = 72,000 JPY
        session.add_all(
            [
                RecurringObligation(
                    user_id=user_a.id,
                    name="Tokyo Rent",
                    merchant_pattern="SUUMO RENT",
                    amount=Decimal("70000.0000"),
                    currency="JPY",
                    cadence="monthly",
                    next_due_date=date(2026, 4, 1),
                    is_confirmed=True,
                    detected_by="user",
                ),
                RecurringObligation(
                    user_id=user_a.id,
                    name="Mobile Phone",
                    merchant_pattern="IIJMIO",
                    amount=Decimal("2000.0000"),
                    currency="JPY",
                    cadence="monthly",
                    next_due_date=date(2026, 4, 20),
                    is_confirmed=True,
                    detected_by="user",
                ),
            ]
        )

        cats = {c.slug: c.id for c in (await session.execute(select(Category))).scalars().all()}

        # Transactions inside cycle [2026-03-25, 2026-04-05]:
        # 1) Paid Rent 70,000 JPY -> MUST NOT BE DOUBLE-COUNTED in cycle_variable_spent_base!
        # 2) Variable expense: 7-Eleven 800 JPY
        # 3) Variable expense: Ichiran Ramen 1,200 JPY
        # 4) Previous-cycle expense (Mar 20) -> outside cycle, ignored!
        session.add_all(
            [
                Transaction(
                    user_id=user_a.id,
                    account_id=mufg.id,
                    tx_type="expense",
                    amount_original=Decimal("70000.0000"),
                    currency_original="JPY",
                    fx_rate_to_base=Decimal("1.00000000"),
                    amount_base=Decimal("70000.0000"),
                    occurred_at=datetime(2026, 4, 1, 9, 0, tzinfo=UTC),
                    merchant_raw_sanitized="SUUMO RENT TOKYO",
                    merchant_normalized="SUUMO RENT TOKYO",
                    category_id=cats["housing_rent"],
                    source_channel="email",
                    confidence_score=0.98,
                    status="auto_confirmed",
                ),
                Transaction(
                    user_id=user_a.id,
                    account_id=mufg.id,
                    tx_type="expense",
                    amount_original=Decimal("800.0000"),
                    currency_original="JPY",
                    fx_rate_to_base=Decimal("1.00000000"),
                    amount_base=Decimal("800.0000"),
                    occurred_at=datetime(2026, 4, 2, 12, 0, tzinfo=UTC),
                    merchant_raw_sanitized="7-ELEVEN SHIBUYA",
                    merchant_normalized="7-ELEVEN SHIBUYA",
                    category_id=cats["convenience_store"],
                    source_channel="batch_screenshot",
                    confidence_score=0.95,
                    status="auto_confirmed",
                ),
                Transaction(
                    user_id=user_a.id,
                    account_id=mufg.id,
                    tx_type="expense",
                    amount_original=Decimal("1200.0000"),
                    currency_original="JPY",
                    fx_rate_to_base=Decimal("1.00000000"),
                    amount_base=Decimal("1200.0000"),
                    occurred_at=datetime(2026, 4, 3, 19, 0, tzinfo=UTC),
                    merchant_raw_sanitized="ICHIRAN RAMEN",
                    merchant_normalized="ICHIRAN RAMEN",
                    category_id=cats["food_dining"],
                    source_channel="batch_screenshot",
                    confidence_score=0.95,
                    status="auto_confirmed",
                ),
                Transaction(
                    user_id=user_a.id,
                    account_id=mufg.id,
                    tx_type="expense",
                    amount_original=Decimal("9999.0000"),
                    currency_original="JPY",
                    fx_rate_to_base=Decimal("1.00000000"),
                    amount_base=Decimal("9999.0000"),
                    occurred_at=datetime(2026, 3, 20, 12, 0, tzinfo=UTC),
                    merchant_raw_sanitized="OLD CYCLE PURCHASE",
                    merchant_normalized="OLD CYCLE PURCHASE",
                    category_id=cats["shopping"],
                    source_channel="email",
                    confidence_score=0.95,
                    status="auto_confirmed",
                ),
            ]
        )

    # 1. Verify Paycheck-Cycle formula with high liquid balance (no warning, no inflation)
    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        sts = await calc.calculate(ro, user_id=user_a.id, as_of_date=as_of)

    assert sts.budget_mode == "paycheck_cycle"
    assert sts.cycle_start_date == date(2026, 3, 25)
    assert sts.cycle_end_date == date(2026, 4, 24)
    assert sts.days_remaining == 20
    assert sts.monthly_income_base == Decimal("280000.0000")
    assert sts.total_cycle_fixed_obligations_base == Decimal("72000.0000")
    assert sts.monthly_savings_target_base == Decimal("40000.0000")
    # Total cycle spend = 72,000 (70k rent + 800 + 1,200), but variable spend = ONLY 2,000!
    assert sts.cycle_spent_base == Decimal("72000.0000")
    assert sts.cycle_variable_spent_base == Decimal("2000.0000")
    # 280,000 - 72,000 - 40,000 - 2,000 = 166,000 JPY (NOT inflated by 500k bank balance!)
    assert sts.safe_to_spend_total == Decimal("166000.0000")
    assert sts.safe_to_spend_daily == Decimal("8300.0000")
    assert sts.liquid_balance_base == Decimal("500000.0000")
    assert sts.cash_buffer_warning is False

    # 2. Lower tracked liquid balance below safe_to_spend_total -> triggers calm cash_buffer_warning
    async with db_manager.tenant_session(user_a.id) as session:
        acct = (await session.execute(select(Account).where(Account.id == mufg_id))).scalar_one()
        acct.current_balance = Decimal("90000.0000")

    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        sts_low = await calc.calculate(ro, user_id=user_a.id, as_of_date=as_of)

    assert sts_low.safe_to_spend_total == Decimal("166000.0000")
    assert sts_low.liquid_balance_base == Decimal("90000.0000")
    assert sts_low.cash_buffer_warning is True

    # 3. Untracked liquid balance (0) -> cash_buffer_warning MUST remain False
    async with db_manager.tenant_session(user_a.id) as session:
        acct = (await session.execute(select(Account).where(Account.id == mufg_id))).scalar_one()
        acct.current_balance = Decimal("0.0000")

    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        sts_zero = await calc.calculate(ro, user_id=user_a.id, as_of_date=as_of)
    assert sts_zero.cash_buffer_warning is False


@pytest.mark.asyncio
async def test_transfer_staged_analysis_from_guest_to_existing_account(
    api_client: AsyncClient,
    test_settings: Settings,
    db_manager: DatabaseManager,
    two_test_users: tuple[User, User],
) -> None:
    """Verify guest who hits 409 on existing email can switch & import staged analysis cleanly."""
    existing_user, _ = two_test_users
    g_resp = await api_client.post("/api/v1/auth/guest")
    assert g_resp.status_code == 200
    guest_uid = uuid.UUID(g_resp.json()["user"]["id"])
    guest_token = g_resp.json()["access_token"]

    try:
        analyze_resp = await api_client.post(
            "/api/v1/onboarding/analyze",
            headers={"Authorization": f"Bearer {guest_token}"},
            files=[("files", ("paypay_5days.csv", _make_short_window_paypay_csv(), "text/csv"))],
        )
        assert analyze_resp.status_code == 200
        analysis_id = analyze_resp.json()["analysis_id"]

        # Existing user signs in and calls /import-staged-from-guest with guest_token + analysis_id
        existing_tok, _ = create_access_token(
            user_id=existing_user.id, email=existing_user.email, settings=test_settings
        )
        transfer_resp = await api_client.post(
            "/api/v1/auth/import-staged-from-guest",
            headers={"Authorization": f"Bearer {existing_tok}"},
            json={"analysis_id": analysis_id, "guest_token": guest_token},
        )
        assert transfer_resp.status_code == 200
        assert transfer_resp.json()["imported_transactions_count"] == 5

        async with db_manager.readonly_tenant_session(existing_user.id) as ro:
            txs = (await ro.execute(select(Transaction))).scalars().all()
            assert len(txs) == 5

        async with db_manager.readonly_tenant_session(guest_uid) as ro_g:
            job = (
                await ro_g.execute(select(IngestJob).where(IngestJob.id == uuid.UUID(analysis_id)))
            ).scalar_one()
            assert job.payload_json.get("purged") is True
            assert "staged_transactions" not in job.payload_json
    finally:
        async with db_manager.admin_session() as session:
            await session.execute(delete(User).where(User.id == guest_uid))
