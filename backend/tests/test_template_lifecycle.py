"""Tests for Pillar 1 Declarative Template Engine & full Self-Healing Lifecycle.

Covers:
1. Pure declarative execution via CSS & XPath selectors + named regexes (ZERO eval/exec, <20ms).
2. Security validation rejecting unsafe XPath expressions and malformed regexes.
3. Full DB-backed lifecycle:
   Unseen email -> LLM extract + synthesize `candidate` (v1)
   -> Shadow validation (2 matching emails) -> Promote to `active`
   -> Steady-state `active` hit ($0 LLM cost, 0 LLM calls, <20ms)
   -> Bank HTML drift -> Automatic degradation (`degraded`), Tier 2 LLM fallback, v2 re-synthesis
   -> Self-healing recovery: v2 promotes to `active` and serves $0 hits again!
"""

from __future__ import annotations

import time
import uuid
from decimal import Decimal

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.db.models import ParserTemplate, User
from app.ingestion import (
    FieldSelectorSpec,
    IngestionService,
    TemplateSpec,
    execute_template,
)
from app.llm import LLMGateway, MockLLMProvider


def _rakuten_v1_html(
    *, merchant: str, amount_str: str, dt_str: str, card_last4: str = "9012"
) -> str:
    return (
        "<html><body>"
        '<div class="rakuten-mail">'
        "<h2>カード利用のお知らせ</h2>"
        '<table class="usage-table">'
        f'<tr><th>利用日時</th><td class="tx-date">{dt_str}</td></tr>'
        f'<tr><th>ご利用先</th><td class="tx-merchant">{merchant}</td></tr>'
        f'<tr><th>ご利用金額</th><td class="tx-amount">{amount_str}</td></tr>'
        f'<tr><th>カード番号</th><td class="tx-card">****-****-****-{card_last4}</td></tr>'
        "</table>"
        "</div></body></html>"
    )


def _rakuten_v2_drifted_html(*, merchant: str, amount_str: str, dt_str: str) -> str:
    """Simulated bank HTML redesign: old table & CSS classes completely replaced."""
    return (
        "<html><body>"
        '<section id="rakuten-modern-v2">'
        '<header class="banner">Rakuten Card Usage Alert</header>'
        '<div class="summary-grid">'
        f'<span data-field="datetime">{dt_str}</span>'
        f'<strong data-field="shop-name">{merchant}</strong>'
        f'<em data-field="charge-jpy">{amount_str}</em>'
        "</div>"
        "</section></body></html>"
    )


def test_declarative_template_engine_css_xpath_and_security_guards() -> None:
    """Verify CSS & XPath declarative extraction, VN/JP normalization, and safety validation."""
    # 1. XPath-based multi-currency VN email (Vietcombank dot-separated VND)
    vcb_html = (
        "<html><body><div id='vcb-alert'>"
        "<p data-k='dt'>15/03/2026 09:45</p>"
        "<p data-k='shop'>Nội dung: HIGHLANDS COFFEE DISTRICT 1</p>"
        "<p data-k='amt'>Số tiền: -1.250.000 VNĐ</p>"
        "</div></body></html>"
    )
    spec = TemplateSpec(
        sender_domain="vietcombank.com.vn",
        subject_regex=r"Thông báo biến động số dư",
        dom_structure_hash="a" * 64,
        fields={
            "occurred_at": FieldSelectorSpec(
                xpath="//p[@data-k='dt']",
                regex=r"(?P<value>\d{2}/\d{2}/\d{4}\s+\d{2}:\d{2})",
            ),
            "merchant": FieldSelectorSpec(
                xpath="//p[@data-k='shop']",
                regex=r"Nội dung:\s*(?P<value>.+)$",
            ),
            "amount": FieldSelectorSpec(
                xpath="//p[@data-k='amt']",
                regex=r"(?P<value>[\d\.]+)\s*VNĐ",
            ),
        },
        currency_hint="VND",
        timezone_hint="Asia/Ho_Chi_Minh",
        thousands_separator=".",
    )

    t0 = time.perf_counter()
    batch = execute_template(
        spec,
        subject="Vietcombank - Thông báo biến động số dư",
        body_html=vcb_html,
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000

    assert elapsed_ms < 20.0
    assert len(batch.items) == 1
    assert batch.items[0].amount == Decimal("1250000.0000")
    assert batch.items[0].currency == "VND"
    assert batch.items[0].merchant == "HIGHLANDS COFFEE DISTRICT 1"

    # 2. Multi-row repeating container HTML extraction via item_container_css
    multi_html = (
        "<html><body><ul class='tx-list'>"
        "<li class='row'><span class='d'>2026/03/10</span>"
        "<span class='m'>LAWSON TOKYO</span><span class='a'>¥480</span></li>"
        "<li class='row'><span class='d'>2026/03/11</span>"
        "<span class='m'>STARBUCKS</span><span class='a'>¥650</span></li>"
        "</ul></body></html>"
    )
    multi_spec = TemplateSpec(
        sender_domain="digest.bank.jp",
        subject_regex=r"Daily Card Digest",
        dom_structure_hash="b" * 64,
        item_container_css="ul.tx-list > li.row",
        fields={
            "occurred_at": FieldSelectorSpec(css="span.d"),
            "merchant": FieldSelectorSpec(css="span.m"),
            "amount": FieldSelectorSpec(css="span.a"),
        },
        currency_hint="JPY",
    )
    multi_batch = execute_template(
        multi_spec,
        subject="Daily Card Digest",
        body_html=multi_html,
    )
    assert len(multi_batch.items) == 2
    assert [i.amount for i in multi_batch.items] == [
        Decimal("480.0000"),
        Decimal("650.0000"),
    ]

    # 3. Security: reject unsafe XPath & invalid regexes
    with pytest.raises(ValidationError):
        FieldSelectorSpec(xpath="document('file:///etc/passwd')")

    with pytest.raises(ValidationError):
        FieldSelectorSpec(regex="[unclosed_group")


@pytest.mark.asyncio
async def test_declarative_template_full_self_healing_lifecycle(
    test_settings: Settings,
    db_manager: DatabaseManager,
    mock_provider: MockLLMProvider,
    llm_gateway: LLMGateway,
    two_test_users: tuple[User, User],
    cleanup_domains: list[str],
) -> None:
    """End-to-end test: Unseen -> candidate -> shadow -> active ($0) -> HTML drift -> self-heal."""
    user_a, _ = two_test_users
    domain = f"card-{uuid.uuid4().hex[:8]}.rakuten.test"
    cleanup_domains.append(domain)
    sender = f"alerts@{domain}"
    subject = "【楽天カード】カード利用のお知らせ"

    service = IngestionService(db=db_manager, gateway=llm_gateway, settings=test_settings)

    # ------------------------------------------------------------------
    # Step 1: Unseen email -> LLM extracts & synthesizes v1 `candidate`
    # ------------------------------------------------------------------
    res1 = await service.ingest_email(
        user_id=user_a.id,
        sender=sender,
        subject=subject,
        body_text=(
            "利用日時: 2026/03/10 12:15\n"
            "ご利用先: STARBUCKS SHIBUYA\n"
            "ご利用金額: ¥1,150\n"
            "カード: ****-****-****-9012"
        ),
        body_html=_rakuten_v1_html(
            merchant="STARBUCKS SHIBUYA",
            amount_str="¥1,150",
            dt_str="2026/03/10 12:15",
        ),
        message_id=f"msg-1-{domain}",
    )
    assert res1.action == "ingested"
    assert res1.telemetry.extraction_tier == "llm"
    assert res1.telemetry.template_status == "candidate"
    assert res1.telemetry.template_version == 1
    assert res1.telemetry.template_event == "synthesized_candidate"
    assert res1.transactions_created == 1
    assert res1.transactions[0].amount_original == Decimal("1150.0000")
    assert res1.transactions[0].currency_original == "JPY"
    assert mock_provider.call_count == 1
    v1_template_id = res1.telemetry.template_id
    assert v1_template_id is not None

    # ------------------------------------------------------------------
    # Step 2: 2nd email -> Shadow validation pass 1/2 (`candidate` -> `shadow`)
    # ------------------------------------------------------------------
    res2 = await service.ingest_email(
        user_id=user_a.id,
        sender=sender,
        subject=subject,
        body_text=("利用日時: 2026/03/11 08:30\nご利用先: SEVEN-ELEVEN SHINJUKU\nご利用金額: ¥680"),
        body_html=_rakuten_v1_html(
            merchant="SEVEN-ELEVEN SHINJUKU",
            amount_str="¥680",
            dt_str="2026/03/11 08:30",
        ),
        message_id=f"msg-2-{domain}",
    )
    assert res2.telemetry.extraction_tier == "llm"
    assert res2.telemetry.template_status == "shadow"
    assert res2.telemetry.shadow_agreed is True
    assert res2.telemetry.template_event == "shadow_pass"
    assert res2.transactions[0].amount_original == Decimal("680.0000")
    assert mock_provider.call_count == 2

    # ------------------------------------------------------------------
    # Step 3: 3rd email -> Shadow validation pass 2/2 -> PROMOTED TO `active`!
    # ------------------------------------------------------------------
    res3 = await service.ingest_email(
        user_id=user_a.id,
        sender=sender,
        subject=subject,
        body_text=("利用日時: 2026/03/12 19:00\nご利用先: AMAZON CO JP\nご利用金額: ¥4,980"),
        body_html=_rakuten_v1_html(
            merchant="AMAZON CO JP",
            amount_str="¥4,980",
            dt_str="2026/03/12 19:00",
        ),
        message_id=f"msg-3-{domain}",
    )
    assert res3.telemetry.template_status == "active"
    assert res3.telemetry.shadow_agreed is True
    assert res3.telemetry.template_event == "promoted_to_active"
    assert mock_provider.call_count == 3

    # ------------------------------------------------------------------
    # Step 4: 4th email -> ACTIVE TEMPLATE HIT ($0 LLM cost, 0 LLM calls, <20ms!)
    # ------------------------------------------------------------------
    calls_before_active = mock_provider.call_count
    res4 = await service.ingest_email(
        user_id=user_a.id,
        sender=sender,
        subject=subject,
        body_text=("利用日時: 2026/03/13 15:45\nご利用先: UNIQLO GINZA\nご利用金額: ¥3,990"),
        body_html=_rakuten_v1_html(
            merchant="UNIQLO GINZA",
            amount_str="¥3,990",
            dt_str="2026/03/13 15:45",
        ),
        message_id=f"msg-4-{domain}",
    )
    assert res4.telemetry.extraction_tier == "template"
    assert res4.telemetry.template_status == "active"
    assert res4.telemetry.template_event == "active_hit"
    assert res4.telemetry.estimated_cost_usd == Decimal("0.000000")
    assert res4.telemetry.latency_ms < 50
    # Critically: ZERO new LLM calls were made!
    assert mock_provider.call_count == calls_before_active
    assert res4.transactions_created == 1
    assert res4.transactions[0].amount_original == Decimal("3990.0000")
    assert res4.transactions[0].merchant_raw_sanitized == "UNIQLO GINZA"

    # ------------------------------------------------------------------
    # Step 5: 5th email -> BANK HTML DRIFT!
    #   v1 degrades -> Tier 2 LLM fallback succeeds seamlessly -> v2 synthesized!
    # ------------------------------------------------------------------
    res5 = await service.ingest_email(
        user_id=user_a.id,
        sender=sender,
        subject=subject,
        body_text=("利用日時: 2026/03/14 21:10\nご利用先: LAWSON ROPPONGI\nご利用金額: ¥8,200"),
        body_html=_rakuten_v2_drifted_html(
            merchant="LAWSON ROPPONGI",
            amount_str="¥8,200",
            dt_str="2026/03/14 21:10",
        ),
        message_id=f"msg-5-{domain}",
    )
    assert res5.action == "ingested"
    assert res5.telemetry.extraction_tier == "llm"
    assert res5.telemetry.template_event == "drift_degraded_and_resynthesized"
    assert res5.telemetry.template_status == "candidate"
    assert res5.telemetry.template_version == 2
    assert res5.transactions_created == 1
    assert res5.transactions[0].amount_original == Decimal("8200.0000")
    assert res5.transactions[0].merchant_raw_sanitized == "LAWSON ROPPONGI"
    # Verify Tier 2 LLM was invoked on drift recovery
    assert mock_provider.call_history[-1]["tier"] == "tier_2_reasoning"

    # Verify DB state: v1 is `degraded` (hit_count=1, fail_count=1), v2 is `candidate`
    async with db_manager.admin_session() as session:
        rows = (
            (
                await session.execute(
                    select(ParserTemplate)
                    .where(ParserTemplate.sender_domain == domain)
                    .order_by(ParserTemplate.version.asc())
                )
            )
            .scalars()
            .all()
        )
        assert len(rows) == 2
        assert rows[0].id == v1_template_id
        assert rows[0].status == "degraded"
        assert rows[0].hit_count == 1
        assert rows[0].fail_count == 1
        assert rows[1].version == 2
        assert rows[1].status == "candidate"

    # ------------------------------------------------------------------
    # Step 6: Self-healing recovery -> v2 passes shadow window -> promotes to `active` -> $0 hit!
    # ------------------------------------------------------------------
    for idx, (merch, amt, dt_val) in enumerate(
        [
            ("FAMILYMART AKASAKA", "¥520", "2026/03/15 09:00"),
            ("MATSUMOTO KIYOSHI", "¥2,450", "2026/03/16 14:20"),
        ],
        start=6,
    ):
        r = await service.ingest_email(
            user_id=user_a.id,
            sender=sender,
            subject=subject,
            body_text=f"利用日時: {dt_val}\nご利用先: {merch}\nご利用金額: {amt}",
            body_html=_rakuten_v2_drifted_html(merchant=merch, amount_str=amt, dt_str=dt_val),
            message_id=f"msg-{idx}-{domain}",
        )
        assert r.telemetry.shadow_agreed is True

    calls_before_v2_active = mock_provider.call_count
    res_v2_hit = await service.ingest_email(
        user_id=user_a.id,
        sender=sender,
        subject=subject,
        body_text="利用日時: 2026/03/17 18:00\nご利用先: BIC CAMERA\nご利用金額: ¥15,800",
        body_html=_rakuten_v2_drifted_html(
            merchant="BIC CAMERA",
            amount_str="¥15,800",
            dt_str="2026/03/17 18:00",
        ),
        message_id=f"msg-8-{domain}",
    )
    assert res_v2_hit.telemetry.extraction_tier == "template"
    assert res_v2_hit.telemetry.template_status == "active"
    assert res_v2_hit.telemetry.template_version == 2
    assert res_v2_hit.telemetry.estimated_cost_usd == Decimal("0.000000")
    assert mock_provider.call_count == calls_before_v2_active
    assert res_v2_hit.transactions[0].amount_original == Decimal("15800.0000")
    assert res_v2_hit.transactions[0].merchant_raw_sanitized == "BIC CAMERA"


@pytest.mark.asyncio
async def test_shadow_validation_mismatch_degrades_buggy_candidate(
    test_settings: Settings,
    db_manager: DatabaseManager,
    mock_provider: MockLLMProvider,
    llm_gateway: LLMGateway,
    two_test_users: tuple[User, User],
    cleanup_domains: list[str],
) -> None:
    """If a candidate disagrees with LLM during shadow validation, degrade and re-synthesize."""
    user_a, _ = two_test_users
    domain = f"shadow-fail-{uuid.uuid4().hex[:8]}.bank.test"
    cleanup_domains.append(domain)
    subject = "Bank Alert"
    html_sample = _rakuten_v1_html(
        merchant="STARBUCKS TOKYO",
        amount_str="¥900",
        dt_str="2026/03/15 10:00",
    )

    from app.ingestion.dom_fingerprint import compute_dom_structure_hash

    dom_hash = compute_dom_structure_hash(html_sample)

    # Seed a deliberately buggy candidate whose amount selector points to a wrong number
    buggy_spec = TemplateSpec(
        sender_domain=domain,
        subject_regex=r"Bank Alert",
        dom_structure_hash=dom_hash,
        fields={
            "occurred_at": FieldSelectorSpec(css="td.tx-date"),
            "merchant": FieldSelectorSpec(css="td.tx-merchant"),
            "amount": FieldSelectorSpec(css="td.tx-card", regex=r"(\d{4})"),
        },
        currency_hint="JPY",
    )
    async with db_manager.admin_session() as session:
        buggy_row = ParserTemplate(
            sender_domain=domain,
            subject_pattern=buggy_spec.subject_regex,
            dom_structure_hash=dom_hash,
            spec_json=buggy_spec.model_dump(mode="json"),
            status="candidate",
            shadow_passes=0,
            version=1,
        )
        session.add(buggy_row)
        await session.flush()
        buggy_id = buggy_row.id

    service = IngestionService(db=db_manager, gateway=llm_gateway, settings=test_settings)
    res = await service.ingest_email(
        user_id=user_a.id,
        sender=f"notify@{domain}",
        subject=subject,
        body_text="利用日時: 2026/03/15 10:00\nご利用先: STARBUCKS TOKYO\nご利用金額: ¥900",
        body_html=html_sample,
        message_id=f"shadow-mismatch-{domain}",
    )

    # User still receives accurate LLM extraction (¥900), NOT buggy card digits (9012)!
    assert res.transactions[0].amount_original == Decimal("900.0000")
    assert res.telemetry.shadow_agreed is False
    assert res.telemetry.template_event == "shadow_mismatch_resynthesized"
    assert res.telemetry.template_version == 2

    async with db_manager.admin_session() as session:
        old_row = (
            await session.execute(select(ParserTemplate).where(ParserTemplate.id == buggy_id))
        ).scalar_one()
        assert old_row.status == "degraded"
        assert old_row.fail_count == 1
