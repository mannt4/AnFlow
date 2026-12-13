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
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.db.models import ParserTemplate, User
from app.ingestion import (
    ExtractedTransactionBatch,
    ExtractedTransactionItem,
    FieldSelectorSpec,
    IngestionService,
    TemplateSpec,
    TemplateSynthesizer,
    compute_dom_structure_hash,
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


# ---------------------------------------------------------------------------
# Milestone 4: Real-World `text/plain` Bank Email Support (MUFG VISA Debit, etc.)
# ---------------------------------------------------------------------------


def _mufg_debit_plain_v1(*, recipient: str, amount_str: str, merchant: str) -> str:
    """Realistic MUFG VISA Debit `text/plain` alert (no body date; fullwidth spaces)."""
    return (
        f"{recipient}様\n\n"
        "三菱ＵＦＪ‐ＶＩＳＡデビットをご利用いただきましてありがとうございます。\n\n"
        "三菱ＵＦＪ‐ＶＩＳＡデビットのご利用がありましたので、ご連絡いたします。\n\n"
        f"ご利用金額（円）　  : {amount_str}\n"
        f"ご利用先　　　　　　: {merchant}\n\n"
        "●「ご利用金額（円）」について\n"
        "プラス金額の場合はお引落し、マイナス金額の場合はご入金となります。\n"
        "========================================================\n"
        "●編集・発行： 株式会社三菱ＵＦＪ銀行\n"
    )


def _mufg_debit_plain_v2_drifted(*, recipient: str, amount_str: str, merchant: str) -> str:
    """Simulated MUFG `text/plain` label-drift redesign (`お引落金額（円）` & `加盟店名`)."""
    return (
        f"{recipient}様\n\n"
        "三菱ＵＦＪ‐ＶＩＳＡデビット ご利用速報（改定版）\n\n"
        f"お引落金額（円）　　: {amount_str}\n"
        f"加盟店名　　　　　　: {merchant}\n\n"
        "--------------------------------------------------------\n"
        "発行元： 株式会社三菱ＵＦＪ銀行\n"
    )


def _mufg_transfer_plain(*, date_str: str, ref_no: str) -> str:
    """Realistic MUFG Direct `text/plain` bank transfer receipt notice."""
    return (
        "三菱ＵＦＪダイレクトをご利用いただき、誠にありがとうございます。\n\n"
        f"{date_str}に振込を受け付けしましたのでご連絡します（受付番号　{ref_no}）。\n"
        "お取引については【入出金明細照会】または【お取引記録(*)】でご確認ください。\n\n"
        "――――――――――――――――――\n"
        "株式会社三菱ＵＦＪ銀行\n"
        "no: 12345678901\n"
    )


def test_plain_text_structural_fingerprint_stability_and_separation() -> None:
    """Two MUFG VISA Debit plain emails hash identically; transfer & drifted layouts differ."""
    debit_a = _mufg_debit_plain_v1(
        recipient="TARO YAMADA",
        amount_str="850",
        merchant="SEVEN-ELEVEN",
    )
    debit_b = _mufg_debit_plain_v1(
        recipient="HANAKO SATO",
        amount_str="12,480",
        merchant="AMAZON CO JP",
    )
    debit_drifted = _mufg_debit_plain_v2_drifted(
        recipient="TARO YAMADA",
        amount_str="1,280",
        merchant="LAWSON TOKYO",
    )
    transfer_a = _mufg_transfer_plain(date_str="2026年10月01日", ref_no="20261001-001")
    transfer_b = _mufg_transfer_plain(date_str="2026年10月15日", ref_no="20261015-999")

    h_debit_a = compute_dom_structure_hash("", debit_a)
    h_debit_b = compute_dom_structure_hash(None, debit_b)
    h_drifted = compute_dom_structure_hash("", debit_drifted)
    h_transfer_a = compute_dom_structure_hash("", transfer_a)
    h_transfer_b = compute_dom_structure_hash("", transfer_b)

    assert h_debit_a == h_debit_b
    assert h_transfer_a == h_transfer_b
    assert h_debit_a != h_transfer_a
    assert h_debit_a != h_drifted
    # Must NEVER collapse to the legacy constant `plain_text_only` hash
    assert h_debit_a != compute_dom_structure_hash("", "")


@pytest.mark.asyncio
async def test_plain_text_template_synthesis_and_llm_fallback(
    llm_gateway: LLMGateway,
    mock_provider: MockLLMProvider,
) -> None:
    """Verify deterministic regex-only `synthesize_from_plain_text` and LLM fallback."""
    synth = TemplateSynthesizer(llm_gateway)
    email_dt = datetime(2026, 10, 15, 3, 20, tzinfo=UTC)
    body = _mufg_debit_plain_v1(
        recipient="TARO YAMADA",
        amount_str="3,480",
        merchant="STARBUCKS SHIBUYA",
    )
    dom_hash = compute_dom_structure_hash("", body)
    seed_batch = ExtractedTransactionBatch(
        items=[
            ExtractedTransactionItem(
                tx_type="expense",
                amount=Decimal("3480"),
                currency="JPY",
                occurred_at=email_dt,
                merchant="STARBUCKS SHIBUYA",
            )
        ],
        source_channel="email",
    )

    spec = synth.synthesize_from_plain_text(
        sender_domain="debit.bk.mufg.jp",
        subject="【三菱ＵＦＪ‐ＶＩＳＡデビット】ご利用のお知らせ",
        body_text=body,
        dom_structure_hash=dom_hash,
        seed_batch=seed_batch,
        received_at=email_dt,
    )
    assert spec is not None
    # Strictly declarative regex-only (ZERO CSS/XPath, ZERO code)
    assert all(f.css is None and f.xpath is None for f in spec.fields.values())

    # Execute synthesized template on a completely different MUFG Debit email at $0, <20ms
    second_dt = datetime(2026, 10, 18, 9, 45, tzinfo=UTC)
    second_body = _mufg_debit_plain_v1(
        recipient="TARO YAMADA",
        amount_str="1,280",
        merchant="FAMILYMART MEGURO",
    )
    t0 = time.perf_counter()
    res = execute_template(
        spec,
        subject="【三菱ＵＦＪ‐ＶＩＳＡデビット】ご利用のお知らせ",
        body_html=None,
        body_text=second_body,
        received_at=second_dt,
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000
    assert elapsed_ms < 20.0
    assert len(res.items) == 1
    assert res.items[0].amount == Decimal("1280.0000")
    assert res.items[0].currency == "JPY"
    assert res.items[0].merchant == "FAMILYMART MEGURO"
    assert res.items[0].occurred_at == second_dt

    # Test LLM fallback for irregular prose-only text/plain email
    irregular_body = "Notice: Charged 2,500 JPY at KIOSK TOKYO on 2026/10/20"
    irregular_dt = datetime(2026, 10, 20, 0, 0, tzinfo=UTC)
    irregular_seed = ExtractedTransactionBatch(
        items=[
            ExtractedTransactionItem(
                tx_type="expense",
                amount=Decimal("2500"),
                currency="JPY",
                occurred_at=irregular_dt,
                merchant="KIOSK TOKYO",
            )
        ],
        source_channel="email",
    )
    mock_provider.enqueue_response(
        {
            "sender_domain": "prose.bank.test",
            "subject_regex": r"Prose Debit",
            "dom_structure_hash": compute_dom_structure_hash("", irregular_body),
            "fields": {
                "amount": {"regex": r"Charged\s+(?P<value>[\d,]+)\s+JPY", "required": True},
                "merchant": {"regex": r"at\s+(?P<value>.+?)\s+on\s+\d{4}", "required": True},
                "occurred_at": {"regex": r"on\s+(?P<value>\d{4}/\d{2}/\d{2})", "required": True},
            },
            "currency_hint": "JPY",
            "tx_type_default": "expense",
            "timezone_hint": "UTC",
        }
    )
    fallback_spec = await synth.synthesize(
        sender_domain="prose.bank.test",
        subject="Prose Debit",
        body_html=None,
        body_text=irregular_body,
        dom_structure_hash=compute_dom_structure_hash("", irregular_body),
        seed_batch=irregular_seed,
    )
    assert fallback_spec is not None
    assert all(f.css is None and f.xpath is None for f in fallback_spec.fields.values())


@pytest.mark.asyncio
async def test_plain_text_full_self_healing_lifecycle_with_label_drift(
    test_settings: Settings,
    db_manager: DatabaseManager,
    mock_provider: MockLLMProvider,
    llm_gateway: LLMGateway,
    two_test_users: tuple[User, User],
    cleanup_domains: list[str],
) -> None:
    """Full `text/plain` MUFG lifecycle: candidate -> shadow -> active ($0) -> drift -> v2."""
    user_a, _ = two_test_users
    domain = f"debit-{uuid.uuid4().hex[:8]}.bk.mufg.test"
    cleanup_domains.append(domain)
    sender = f"mufg-debit@{domain}"
    subject = "【三菱ＵＦＪ‐ＶＩＳＡデビット】ご利用のお知らせ"

    service = IngestionService(db=db_manager, gateway=llm_gateway, settings=test_settings)

    # 1. Unseen text/plain email -> Tier 1 LLM extract + synthesize v1 candidate
    res1 = await service.ingest_email(
        user_id=user_a.id,
        sender=sender,
        subject=subject,
        body_text=_mufg_debit_plain_v1(
            recipient="TARO YAMADA",
            amount_str="1,150",
            merchant="STARBUCKS SHIBUYA",
        ),
        body_html=None,
        received_at=datetime(2026, 10, 1, 3, 15, tzinfo=UTC),
        message_id=f"plain-1-{domain}",
    )
    assert res1.action == "ingested"
    assert res1.telemetry.extraction_tier == "llm"
    assert res1.telemetry.template_status == "candidate"
    assert res1.telemetry.template_version == 1
    assert res1.telemetry.template_event == "synthesized_candidate"
    assert res1.transactions[0].amount_original == Decimal("1150.0000")
    assert res1.transactions[0].merchant_raw_sanitized == "STARBUCKS SHIBUYA"
    v1_id = res1.telemetry.template_id
    assert v1_id is not None

    # 2 & 3. Two matching text/plain emails -> shadow validation -> promote to ACTIVE
    for idx, (amt, merch, day) in enumerate(
        [("680", "SEVEN-ELEVEN SHINJUKU", 2), ("4,980", "AMAZON CO JP", 3)],
        start=2,
    ):
        r = await service.ingest_email(
            user_id=user_a.id,
            sender=sender,
            subject=subject,
            body_text=_mufg_debit_plain_v1(recipient="TARO YAMADA", amount_str=amt, merchant=merch),
            body_html=None,
            received_at=datetime(2026, 10, day, 5, 0, tzinfo=UTC),
            message_id=f"plain-{idx}-{domain}",
        )
        assert r.telemetry.shadow_agreed is True
        if idx == 2:
            assert r.telemetry.template_status == "shadow"
        else:
            assert r.telemetry.template_status == "active"
            assert r.telemetry.template_event == "promoted_to_active"

    # 4. 4th text/plain email -> ACTIVE TEMPLATE HIT ($0, 0 LLM calls, <50ms!)
    calls_before = mock_provider.call_count
    res4 = await service.ingest_email(
        user_id=user_a.id,
        sender=sender,
        subject=subject,
        body_text=_mufg_debit_plain_v1(
            recipient="TARO YAMADA",
            amount_str="3,990",
            merchant="UNIQLO GINZA",
        ),
        body_html=None,
        received_at=datetime(2026, 10, 4, 6, 30, tzinfo=UTC),
        message_id=f"plain-4-{domain}",
    )
    assert res4.telemetry.extraction_tier == "template"
    assert res4.telemetry.template_status == "active"
    assert res4.telemetry.template_event == "active_hit"
    assert res4.telemetry.estimated_cost_usd == Decimal("0.000000")
    assert res4.telemetry.latency_ms < 50
    assert mock_provider.call_count == calls_before
    assert res4.transactions[0].amount_original == Decimal("3990.0000")
    assert res4.transactions[0].merchant_raw_sanitized == "UNIQLO GINZA"

    # 5. Label drift on text/plain (`ご利用金額（円）` -> `お引落金額（円）`)
    #    v1 degrades -> Tier 2 LLM fallback succeeds -> v2 candidate synthesized!
    res5 = await service.ingest_email(
        user_id=user_a.id,
        sender=sender,
        subject=subject,
        body_text=_mufg_debit_plain_v2_drifted(
            recipient="TARO YAMADA",
            amount_str="8,200",
            merchant="LAWSON ROPPONGI",
        ),
        body_html=None,
        received_at=datetime(2026, 10, 5, 8, 10, tzinfo=UTC),
        message_id=f"plain-5-{domain}",
    )
    assert res5.action == "ingested"
    assert res5.telemetry.extraction_tier == "llm"
    assert res5.telemetry.template_event == "drift_degraded_and_resynthesized"
    assert res5.telemetry.template_status == "candidate"
    assert res5.telemetry.template_version == 2
    assert res5.transactions[0].amount_original == Decimal("8200.0000")
    assert res5.transactions[0].merchant_raw_sanitized == "LAWSON ROPPONGI"

    # 6 & 7. v2 passes shadow window -> promotes to ACTIVE
    for idx, (amt, merch, day) in enumerate(
        [("520", "FAMILYMART AKASAKA", 6), ("2,450", "BIC CAMERA", 7)],
        start=6,
    ):
        r = await service.ingest_email(
            user_id=user_a.id,
            sender=sender,
            subject=subject,
            body_text=_mufg_debit_plain_v2_drifted(
                recipient="TARO YAMADA", amount_str=amt, merchant=merch
            ),
            body_html=None,
            received_at=datetime(2026, 10, day, 9, 0, tzinfo=UTC),
            message_id=f"plain-{idx}-{domain}",
        )
        assert r.telemetry.shadow_agreed is True

    # 8. v2 serves $0 active hit again (ZERO extraction or categorization LLM calls)
    calls_before_v2 = mock_provider.call_count
    res8 = await service.ingest_email(
        user_id=user_a.id,
        sender=sender,
        subject=subject,
        body_text=_mufg_debit_plain_v2_drifted(
            recipient="TARO YAMADA",
            amount_str="1,980",
            merchant="STARBUCKS MEGURO",
        ),
        body_html=None,
        received_at=datetime(2026, 10, 8, 11, 0, tzinfo=UTC),
        message_id=f"plain-8-{domain}",
    )
    assert res8.telemetry.extraction_tier == "template"
    assert res8.telemetry.template_status == "active"
    assert res8.telemetry.template_version == 2
    assert res8.telemetry.estimated_cost_usd == Decimal("0.000000")
    assert mock_provider.call_count == calls_before_v2
    assert res8.transactions[0].amount_original == Decimal("1980.0000")
    assert res8.transactions[0].merchant_raw_sanitized == "STARBUCKS MEGURO"
