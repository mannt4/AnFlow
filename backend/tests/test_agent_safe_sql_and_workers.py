"""Pillar 4 tests: Safe SQL Security + RLS, LangGraph Agent E2E, Proactive Workers & Auth APIs.

Covers:
1. Safe SQL `sqlglot` AST security matrix (blocks DROP/DELETE/UPDATE/INSERT/ALTER/TRUNCATE,
   stacked queries, CTE writes, pg_catalog, information_schema, non-whitelisted `users`,
   `set_config`, `pg_sleep`, `FOR UPDATE`, and enforces LIMIT <= 100).
2. Live PostgreSQL `readonly_agent` + RLS proof: crafted `SELECT * FROM transactions` without
   `WHERE` (and `v_spending_transactions`) returns ONLY the active user's rows.
3. Bounded SQL self-repair loop in LangGraph (succeeds on retry, halts cleanly at max 2 repairs).
4. Full E2E pipeline: JWT Auth -> Mock Email -> Privacy Gate -> Ledger -> LangGraph Agent
   returning exact grounded numbers (both JSON & SSE stream).
5. Proactive Worker + Postgres Job Queue: Ghost Subscription Hunter + Weekly Guilt-Free Digest
   with 100% idempotency and zero duplicate alerts.
6. 1-Click Recruiter Sandbox & unauthenticated 401 defense.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.agent.graph import FinancialAgent, detect_locale, format_money_prose
from app.agent.safe_sql import SafeSQLExecutor, validate_and_rewrite_sql
from app.core.config import Settings
from app.core.database import DatabaseManager
from app.db.models import Account, IngestJob, ProactiveAlert, RecurringObligation, Transaction, User
from app.llm.gateway import LLMGateway
from app.llm.mock_provider import MockLLMProvider
from app.workers.proactive import ProactiveWorkerService
from app.workers.queue import PostgresJobQueue
from app.workers.scheduler import BackgroundWorkerRunner


@pytest.mark.parametrize(
    ("malicious_sql", "expected_code"),
    [
        ("DROP TABLE transactions", "non_select_root"),
        ("DELETE FROM transactions WHERE 1=1", "non_select_root"),
        ("UPDATE transactions SET amount_base = 0", "non_select_root"),
        (
            "INSERT INTO transactions (user_id, tx_type) VALUES ('0000', 'expense')",
            "non_select_root",
        ),
        ("TRUNCATE TABLE transactions", "non_select_root"),
        ("ALTER TABLE transactions ADD COLUMN hacked text", "non_select_root"),
        ("SELECT * FROM transactions; DROP TABLE transactions;", "multiple_statements"),
        (
            "WITH d AS (DELETE FROM transactions RETURNING *) SELECT * FROM d",
            "cte_write_blocked",
        ),
        ("SELECT * FROM pg_catalog.pg_tables", "system_catalog_blocked"),
        ("SELECT * FROM information_schema.tables", "system_catalog_blocked"),
        ("SELECT * FROM pg_roles", "system_table_blocked"),
        ("SELECT * FROM users", "table_not_whitelisted"),
        ("SELECT * FROM parser_templates", "table_not_whitelisted"),
        (
            "SELECT set_config("
            "'app.current_user_id', '11111111-1111-1111-1111-111111111111', true)",
            "forbidden_function",
        ),
        ("SELECT pg_sleep(10)", "forbidden_function"),
        ("SELECT current_setting('app.current_user_id')", "forbidden_function"),
        ("SELECT * FROM transactions FOR UPDATE", "row_lock_blocked"),
    ],
)
def test_safe_sql_ast_validator_blocks_all_malicious_queries(
    malicious_sql: str,
    expected_code: str,
) -> None:
    """`sqlglot` AST validator MUST block every DML, DDL, CTE write, catalog, and RLS escape."""
    res = validate_and_rewrite_sql(malicious_sql, max_limit=100)
    assert res.valid is False, f"Expected SQL to be blocked: {malicious_sql}"
    assert res.violation_code == expected_code


def test_safe_sql_ast_enforces_limit_cap_and_allows_valid_analytics() -> None:
    """Valid SELECT queries get mandatory LIMIT <= 100 attached or capped cleanly."""
    r1 = validate_and_rewrite_sql("SELECT merchant_raw_sanitized, amount_base FROM transactions")
    assert r1.valid is True
    assert r1.normalized_sql is not None
    assert "LIMIT 100" in r1.normalized_sql.upper()
    assert r1.enforced_limit == 100

    r2 = validate_and_rewrite_sql("SELECT id FROM transactions LIMIT 5000")
    assert r2.valid is True
    assert r2.normalized_sql is not None
    assert "LIMIT 100" in r2.normalized_sql.upper()
    assert r2.enforced_limit == 100

    r3 = validate_and_rewrite_sql(
        "WITH top_m AS ("
        "  SELECT merchant_raw_sanitized, SUM(amount_base) AS s "
        "  FROM v_spending_transactions GROUP BY merchant_raw_sanitized"
        ") SELECT * FROM top_m ORDER BY s DESC LIMIT 10"
    )
    assert r3.valid is True
    assert r3.enforced_limit == 10
    assert r3.tables_referenced == ["v_spending_transactions"]


@pytest.mark.asyncio
async def test_safe_sql_live_rls_isolation_without_where_clause(
    test_settings: Settings,
    db_manager: DatabaseManager,
    llm_gateway: LLMGateway,
    two_test_users: tuple[User, User],
) -> None:
    """Crafted `SELECT * FROM transactions` WITHOUT `WHERE` returns ONLY active user's rows."""
    user_a, user_b = two_test_users
    executor = SafeSQLExecutor(db=db_manager, gateway=llm_gateway, settings=test_settings)

    async with db_manager.tenant_session(user_a.id) as s_a:
        s_a.add(
            Transaction(
                user_id=user_a.id,
                tx_type="expense",
                amount_original=Decimal("1200.0000"),
                currency_original="JPY",
                fx_rate_to_base=Decimal("1.00000000"),
                amount_base=Decimal("1200.0000"),
                occurred_at=datetime(2026, 3, 15, 10, 0, tzinfo=UTC),
                merchant_raw_sanitized="ALICE RAMEN ONLY",
                source_channel="email",
                confidence_score=0.95,
                status="auto_confirmed",
            )
        )

    async with db_manager.tenant_session(user_b.id) as s_b:
        s_b.add(
            Transaction(
                user_id=user_b.id,
                tx_type="expense",
                amount_original=Decimal("999000.0000"),
                currency_original="VND",
                fx_rate_to_base=Decimal("1.00000000"),
                amount_base=Decimal("999000.0000"),
                occurred_at=datetime(2026, 3, 15, 11, 0, tzinfo=UTC),
                merchant_raw_sanitized="BOB SECRET PHO",
                source_channel="email",
                confidence_score=0.95,
                status="auto_confirmed",
            )
        )

    # 1. Crafted SELECT * FROM transactions with NO WHERE clause under User A
    res_a = await executor.execute_sql(user_id=user_a.id, sql="SELECT * FROM transactions")
    assert res_a.success is True
    assert res_a.row_count == 1
    assert res_a.rows[0]["user_id"] == str(user_a.id)
    assert res_a.rows[0]["merchant_raw_sanitized"] == "ALICE RAMEN ONLY"

    # 2. Crafted SELECT * FROM v_spending_transactions (security_invoker=true) under User A
    res_view = await executor.execute_sql(
        user_id=user_a.id,
        sql="SELECT user_id, merchant_raw_sanitized FROM v_spending_transactions",
    )
    assert res_view.success is True
    assert res_view.row_count == 1
    assert res_view.rows[0]["user_id"] == str(user_a.id)

    # 3. Explicit cross-tenant WHERE targeting User B returns 0 rows
    crafted_cross_sql = f"SELECT id FROM transactions WHERE user_id = '{user_b.id}'"  # noqa: S608
    res_cross = await executor.execute_sql(
        user_id=user_a.id,
        sql=crafted_cross_sql,
    )
    assert res_cross.success is True
    assert res_cross.row_count == 0


@pytest.mark.asyncio
async def test_langgraph_safe_sql_bounded_self_repair_loop(
    test_settings: Settings,
    db_manager: DatabaseManager,
    llm_gateway: LLMGateway,
    mock_provider: MockLLMProvider,
    two_test_users: tuple[User, User],
) -> None:
    """Verify LangGraph `safe_sql_node` repairs up to 2 failing SQL attempts and bounds retries."""
    user_a, _ = two_test_users
    async with db_manager.tenant_session(user_a.id) as session:
        session.add(
            Transaction(
                user_id=user_a.id,
                tx_type="expense",
                amount_original=Decimal("4800.0000"),
                currency_original="JPY",
                fx_rate_to_base=Decimal("1.00000000"),
                amount_base=Decimal("4800.0000"),
                occurred_at=datetime(2026, 3, 15, 12, 0, tzinfo=UTC),
                merchant_raw_sanitized="UNIQLO SHIBUYA",
                source_channel="email",
                confidence_score=0.95,
                status="auto_confirmed",
            )
        )

    # Queue: attempt 1 blocked by AST (DROP), attempt 2 fails DB (bad col), attempt 3 succeeds!
    mock_provider.enqueue_response({"sql": "DROP TABLE transactions", "explanation": "bad1"})
    mock_provider.enqueue_response(
        {"sql": "SELECT nonexistent_column FROM transactions", "explanation": "bad2"}
    )
    mock_provider.enqueue_response(
        {
            "sql": (
                "SELECT merchant_raw_sanitized, amount_base FROM transactions "
                "ORDER BY amount_base DESC LIMIT 5"
            ),
            "explanation": "repaired",
        }
    )

    agent = FinancialAgent(db=db_manager, gateway=llm_gateway, settings=test_settings)
    resp = await agent.run(
        user_id=user_a.id,
        question="Run a SQL query for my largest transaction",
        as_of_date=date(2026, 3, 20),
    )
    assert resp.intent == "ad_hoc_sql"
    assert resp.tool_badge == "sandboxed_sql"
    assert resp.sql_attempts == 3
    assert len(resp.sql_validation_log) == 3
    assert resp.sql_validation_log[0]["violation_code"] == "non_select_root"
    assert resp.sql_validation_log[1]["violation_code"] == "db_execution_error"
    assert resp.sql_validation_log[2]["success"] is True
    assert resp.table_rows[0]["merchant_raw_sanitized"] == "UNIQLO SHIBUYA"
    assert resp.table_rows[0]["amount_base"] == "4800.0000"
    assert "¥4,800" in resp.answer
    assert any("4800.0000" in c.value for c in resp.citations)

    # Now queue 3 bad queries -> loop MUST halt after 3 attempts (initial + 2 repairs)
    for _ in range(3):
        mock_provider.enqueue_response({"sql": "SELECT * FROM pg_catalog.pg_tables"})
    fail_resp = await agent.run(
        user_id=user_a.id,
        question="Run SQL query on top merchants",
        as_of_date=date(2026, 3, 20),
    )
    assert fail_resp.sql_attempts == 3
    assert fail_resp.error is not None
    assert "could not complete" in fail_resp.answer.lower()


@pytest.mark.asyncio
async def test_e2e_mock_email_to_ledger_to_langgraph_agent_grounded_numbers(
    api_client: AsyncClient,
    two_test_users: tuple[User, User],
    cleanup_domains: list[str],
) -> None:
    """Full E2E: JWT Auth -> Account -> Mock Email -> Ledger -> LangGraph Agent (JSON + SSE)."""
    user_a, _ = two_test_users
    domain = f"e2e-{uuid.uuid4().hex[:8]}.rakuten.test"
    cleanup_domains.append(domain)

    # 1. Authenticate via JWT Dev Token endpoint
    auth_resp = await api_client.post(
        "/api/v1/auth/dev-token",
        json={"user_id": str(user_a.id)},
    )
    assert auth_resp.status_code == 200
    token = auth_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Unauthenticated access to ledger MUST return 401
    unauth = await api_client.get("/api/v1/ledger/safe-to-spend")
    assert unauth.status_code == 401

    # 2. Update profile savings target & create MUFG account
    prof_resp = await api_client.patch(
        "/api/v1/auth/me",
        headers=headers,
        json={"monthly_savings_target": "30000", "cycle_start_day": 1},
    )
    assert prof_resp.status_code == 200

    acct_resp = await api_client.post(
        "/api/v1/accounts",
        headers=headers,
        json={
            "name": "MUFG Main",
            "institution": "MUFG",
            "currency": "JPY",
            "account_type": "bank",
            "last4_masked": "****9012",
            "current_balance": "130000",
        },
    )
    assert acct_resp.status_code == 201

    # 3. Ingest mock email -> Privacy Gate -> Extraction -> Pillar 2 -> Pillar 3 -> Ledger
    email_resp = await api_client.post(
        "/api/v1/ingest/mock-email",
        json={
            "user_id": str(user_a.id),
            "sender": f"alerts@{domain}",
            "subject": "Rakuten Card Usage",
            "body_text": (
                "利用日時: 2026/03/15 12:30\n"
                "ご利用先: ICHIRAN RAMEN SHIBUYA\n"
                "ご利用金額: ¥1,380\n"
                "カード: 4532-0151-1283-9012"
            ),
            "message_id": f"e2e-{uuid.uuid4().hex[:8]}",
        },
    )
    assert email_resp.status_code == 200
    email_body = email_resp.json()
    assert email_body["transactions_created"] == 1
    assert Decimal(email_body["transactions"][0]["amount_original"]) == Decimal("1380.0000")

    # 4. Query LangGraph Agent for Spending Breakdown (exact grounded number 1380.0000!)
    spend_resp = await api_client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={"question": "How much did I spend in March?", "as_of_date": "2026-03-22"},
    )
    assert spend_resp.status_code == 200
    spend_data = spend_resp.json()
    assert spend_data["tool_badge"] == "typed_tool"
    assert spend_data["tool_name"] == "get_spending_breakdown"
    assert spend_data["data"]["total_net_spending_base"] == "1380.0000"
    assert "¥1,380" in spend_data["answer"]
    assert "1380.0000" not in spend_data["answer"]
    assert "merged duplicates excluded" not in spend_data["answer"].lower()
    assert any(c["value"] == "1380.0000" for c in spend_data["citations"])
    assert spend_data["execution_path"] == [
        "router_node",
        "typed_tools_node",
        "synthesizer_node",
    ]
    assert spend_data["trace_id"]
    assert spend_data["langfuse_metadata"]["selected_tool"] == "get_spending_breakdown"

    # 5. Query LangGraph Agent for Safe-to-Spend (130,000 - 0 - 30,000 = 100,000 / 10d = 10,000/d)
    sts_resp = await api_client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={"question": "What is my safe to spend today?", "as_of_date": "2026-03-22"},
    )
    assert sts_resp.status_code == 200
    sts_data = sts_resp.json()
    assert sts_data["tool_name"] == "calculate_safe_to_spend"
    assert sts_data["data"]["safe_to_spend_total"] == "100000.0000"
    assert sts_data["data"]["safe_to_spend_daily"] == "10000.0000"
    assert "¥100,000" in sts_data["answer"]
    assert "¥10,000" in sts_data["answer"]
    assert "100000.0000" not in sts_data["answer"]
    assert "computed deterministically" not in sts_data["answer"].lower()
    assert any(c["value"] == "100000.0000" for c in sts_data["citations"])

    # 6. Verify SSE streaming endpoint emits node events and final payload
    stream_resp = await api_client.post(
        "/api/v1/agent/chat/stream",
        headers=headers,
        json={"question": "What is my safe to spend today?", "as_of_date": "2026-03-22"},
    )
    assert stream_resp.status_code == 200
    stream_text = stream_resp.text
    assert "event: node" in stream_text
    assert "event: final" in stream_text
    assert "100000.0000" in stream_text


@pytest.mark.asyncio
async def test_proactive_worker_postgres_job_queue_ghost_subscriptions_and_weekly_digest(
    test_settings: Settings,
    db_manager: DatabaseManager,
    two_test_users: tuple[User, User],
) -> None:
    """Verify Postgres job queue (`SKIP LOCKED`), Ghost Subscription Hunter, and Weekly Digest."""
    user_a, _ = two_test_users
    as_of = date(2026, 3, 28)

    async with db_manager.tenant_session(user_a.id) as session:
        cash = Account(
            user_id=user_a.id,
            name="Cash Wallet",
            institution="Cash",
            currency="JPY",
            account_type="cash",
            current_balance=Decimal("25000.0000"),
            last_reconciled_at=None,  # Never reconciled -> triggers gentle cash prompt!
        )
        session.add(cash)
        await session.flush()

        # Seed 3 monthly Spotify charges (Jan 1, Jan 31, Mar 1 -> next due Mar 31 = in 3 days!)
        for charge_date in (date(2026, 1, 1), date(2026, 1, 31), date(2026, 3, 1)):
            session.add(
                Transaction(
                    user_id=user_a.id,
                    account_id=cash.id,
                    tx_type="expense",
                    amount_original=Decimal("980.0000"),
                    currency_original="JPY",
                    fx_rate_to_base=Decimal("1.00000000"),
                    amount_base=Decimal("980.0000"),
                    occurred_at=datetime.combine(charge_date, datetime.min.time(), tzinfo=UTC)
                    + timedelta(hours=9),
                    merchant_raw_sanitized="SPOTIFY JAPAN",
                    merchant_normalized="SPOTIFY JAPAN",
                    source_channel="email",
                    confidence_score=0.95,
                    status="auto_confirmed",
                )
            )

    # Enqueue proactive jobs into Postgres `ingest_jobs` queue and process them
    queue = PostgresJobQueue(db=db_manager)
    job1_id = await queue.enqueue(
        user_id=user_a.id,
        channel="system",
        job_type="ghost_subscription_hunt",
        payload_json={"as_of_date": as_of.isoformat()},
    )
    job2_id = await queue.enqueue(
        user_id=user_a.id,
        channel="system",
        job_type="weekly_digest",
        payload_json={"as_of_date": as_of.isoformat()},
    )

    runner = BackgroundWorkerRunner(db=db_manager, settings=test_settings)
    processed_count = await runner.process_pending_jobs(max_jobs=10)
    assert processed_count == 2

    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        jobs = (
            (await ro.execute(select(IngestJob).where(IngestJob.id.in_([job1_id, job2_id]))))
            .scalars()
            .all()
        )
        assert len(jobs) == 2
        assert all(j.status == "done" for j in jobs)

        obs = (await ro.execute(select(RecurringObligation))).scalars().all()
        assert len(obs) == 1
        assert obs[0].merchant_pattern == "SPOTIFY JAPAN"
        assert obs[0].detected_by == "agent"
        assert obs[0].is_confirmed is False

        alerts = (await ro.execute(select(ProactiveAlert))).scalars().all()
        alert_types = {a.alert_type for a in alerts}
        assert alert_types == {"ghost_subscription", "weekly_digest"}

        digest_alert = next(a for a in alerts if a.alert_type == "weekly_digest")
        assert "Cash Wallet" in digest_alert.body
        assert len(digest_alert.payload_json["stale_cash_accounts"]) == 1

    # Re-running proactive cycle for the same week MUST be 100% idempotent (0 duplicate alerts)
    worker = ProactiveWorkerService(db=db_manager)
    rerun = await worker.run_proactive_cycle_for_user(user_id=user_a.id, as_of_date=as_of)
    assert rerun.ghost_alerts_created == 0
    assert rerun.weekly_digest_created is False


@pytest.mark.asyncio
async def test_recruiter_sandbox_session_endpoint(
    api_client: AsyncClient,
    db_manager: DatabaseManager,
) -> None:
    """1-Click Recruiter Sandbox spins up isolated seeded multi-currency user with valid JWT."""
    from sqlalchemy import delete

    sb_resp = await api_client.post("/api/v1/auth/sandbox")
    assert sb_resp.status_code == 200
    sb_data = sb_resp.json()
    assert sb_data["mode"] == "sandbox"
    token = sb_data["access_token"]
    sandbox_uid = uuid.UUID(sb_data["user"]["id"])
    headers = {"Authorization": f"Bearer {token}"}

    try:
        sts_resp = await api_client.get("/api/v1/ledger/safe-to-spend", headers=headers)
        assert sts_resp.status_code == 200
        assert Decimal(sts_resp.json()["liquid_balance_base"]) > Decimal("0")

        hitl_resp = await api_client.get("/api/v1/hitl/pending", headers=headers)
        assert hitl_resp.status_code == 200
        assert len(hitl_resp.json()) >= 1

        # Verify recurring obligations + alerts REST endpoints under Bearer JWT
        ob_create = await api_client.post(
            "/api/v1/recurring-obligations",
            headers=headers,
            json={
                "name": "iCloud+",
                "merchant_pattern": "APPLE ICLOUD",
                "amount": "400",
                "currency": "JPY",
                "cadence": "monthly",
                "next_due_date": "2026-04-01",
                "is_confirmed": True,
            },
        )
        assert ob_create.status_code == 201
        ob_list = await api_client.get("/api/v1/recurring-obligations", headers=headers)
        assert ob_list.status_code == 200
        assert len(ob_list.json()) >= 2

        pro_run = await api_client.post("/api/v1/alerts/run-proactive", headers=headers)
        assert pro_run.status_code == 200
        alerts_resp = await api_client.get("/api/v1/alerts", headers=headers)
        assert alerts_resp.status_code == 200
        assert len(alerts_resp.json()) >= 1

        # Verify anomaly detection tool via LangGraph agent
        anom_resp = await api_client.post(
            "/api/v1/agent/chat",
            headers=headers,
            json={"question": "Are there any unusual spending anomalies?"},
        )
        assert anom_resp.status_code == 200
        assert anom_resp.json()["tool_name"] == "detect_spending_anomalies"
    finally:
        async with db_manager.admin_session() as session:
            await session.execute(delete(User).where(User.id == sandbox_uid))


def test_prose_currency_formatting_and_locale_detection() -> None:
    """Zero-decimal JPY/VND prose formatting with commas + VI/EN/JA auto-detection."""
    assert format_money_prose(Decimal("302899.9810"), "JPY") == "¥302,900"
    assert format_money_prose("15942.1043", "JPY") == "¥15,942"
    assert format_money_prose(Decimal("50887000.0000"), "VND") == "₫50,887,000"
    assert format_money_prose(Decimal("-1250.4"), "JPY") == "-¥1,250"
    assert format_money_prose(Decimal("20.0000"), "USD") == "$20.00"

    assert detect_locale("Hôm nay mình tiêu an toàn được bao nhiêu?") == "vi"
    assert detect_locale("Chi tieu thang nay bao nhieu?") == "vi"
    assert detect_locale("What is my safe to spend today?") == "en"
    assert detect_locale("今月あと使えるお金はいくらですか？") == "ja"
    assert detect_locale("What is my safe to spend?", explicit_locale="vi") == "vi"
    assert detect_locale("Hôm nay tiêu bao nhiêu?", explicit_locale="en") == "en"


@pytest.mark.asyncio
async def test_agent_vietnamese_vs_english_synthesis_and_decimal_preservation(
    api_client: AsyncClient,
    two_test_users: tuple[User, User],
) -> None:
    """Vietnamese & English chat requests return natural localized prose with exact Decimal data."""
    user_a, user_b = two_test_users

    # Authenticate User A (JPY) and User B (VND)
    auth_a = await api_client.post("/api/v1/auth/dev-token", json={"user_id": str(user_a.id)})
    headers_a = {"Authorization": f"Bearer {auth_a.json()['access_token']}"}
    await api_client.patch(
        "/api/v1/auth/me",
        headers=headers_a,
        json={"monthly_savings_target": "30000", "cycle_start_day": 1},
    )
    await api_client.post(
        "/api/v1/accounts",
        headers=headers_a,
        json={
            "name": "MUFG",
            "institution": "MUFG",
            "currency": "JPY",
            "account_type": "bank",
            "current_balance": "332899.9810",
        },
    )

    # 1. Auto-detect Vietnamese without explicit locale
    vi_resp = await api_client.post(
        "/api/v1/agent/chat",
        headers=headers_a,
        json={
            "question": "Hôm nay mình tiêu an toàn được bao nhiêu?",
            "as_of_date": "2026-03-13",
        },
    )
    assert vi_resp.status_code == 200
    vi_body = vi_resp.json()
    assert vi_body["tool_name"] == "calculate_safe_to_spend"
    assert "Hôm nay bạn có thể tiêu an toàn" in vi_body["answer"]
    assert "¥302,900" in vi_body["answer"]
    assert "¥15,942" in vi_body["answer"]
    assert "302899.9810" not in vi_body["answer"]
    assert "15942.1043" not in vi_body["answer"]
    assert "Computed deterministically" not in vi_body["answer"]
    # Exact Decimal preserved in structured data and citations!
    assert vi_body["data"]["safe_to_spend_total"] == "302899.9810"
    assert vi_body["data"]["safe_to_spend_daily"] == "15942.1043"
    assert any(c["value"] == "302899.9810" for c in vi_body["citations"])

    # 2. Explicit locale="en" overrides Vietnamese text cleanly
    en_resp = await api_client.post(
        "/api/v1/agent/chat",
        headers=headers_a,
        json={
            "question": "Hôm nay mình tiêu an toàn được bao nhiêu?",
            "as_of_date": "2026-03-13",
            "locale": "en",
        },
    )
    assert en_resp.status_code == 200
    en_body = en_resp.json()
    assert "You can safely spend ¥15,942/day" in en_body["answer"]
    assert "¥302,900" in en_body["answer"]
    assert "computed deterministically" not in en_body["answer"].lower()

    # 3. VND User B gets zero-decimal ₫ formatting in Vietnamese prose & SSE stream
    auth_b = await api_client.post("/api/v1/auth/dev-token", json={"user_id": str(user_b.id)})
    headers_b = {"Authorization": f"Bearer {auth_b.json()['access_token']}"}
    await api_client.post(
        "/api/v1/accounts",
        headers=headers_b,
        json={
            "name": "Vietcombank",
            "institution": "VCB",
            "currency": "VND",
            "account_type": "bank",
            "current_balance": "50887000",
        },
    )
    vnd_resp = await api_client.post(
        "/api/v1/agent/chat",
        headers=headers_b,
        json={
            "question": "What is my safe to spend today?",
            "as_of_date": "2026-03-22",
            "locale": "vi",
        },
    )
    assert vnd_resp.status_code == 200
    vnd_body = vnd_resp.json()
    assert "₫50,887,000" in vnd_body["answer"]
    assert "50887000.0000" not in vnd_body["answer"]
    assert vnd_body["data"]["safe_to_spend_total"] == "50887000.0000"
