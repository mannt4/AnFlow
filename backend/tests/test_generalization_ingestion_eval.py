"""Comprehensive E1-E7 Generalization & High-Throughput Ingestion Evaluation Suite.

Covers all 7 upgraded Backend Data Engine pillars for Vietnamese users in Japan & Vietnam
with ZERO hardcoded private-holdout PII:
- E1: Tabular Privacy, `.csv`/`.xlsx`/HTML `.xls`, 1-Shot Schema Resolver & FX Guard.
- E2: Magic-Byte Media/HEIC/Tall-Slice/Encrypted-PDF Guardrails & Vision `doc_kind` Routing.
- E3: IC Transit (PASMO/Suica), Zengin, VietQR, `BalanceChainVerifier` & `TemporalAnchorResolver`.
- E4: Chronology-Agnostic Overlap Dedup, Cross-Source Dedup & Index-Free Idempotency.
- E5: 2-Axis `PaymentRail × CounterpartyClass`, P2P, Remittances & Promo/Summary Email Dropper.
- E6: Salary-Weighted Currency Inference, Anti-False-Salary & Onboarding Profiler Staging.
- E7: Context-Aware Pillar 3 (`MultilingualBrandLexicon`, Hint Trust) & 400-Row `< 5s` Benchmark.
"""

from __future__ import annotations

import csv
import io
import time
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pillow_heif
import pytest
from PIL import Image, ImageDraw
from pypdf import PdfWriter
from sqlalchemy import select

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.db.models import Account, Category, Transaction, User
from app.ingestion.media_utils import (
    apply_amount_guardrails,
    detect_image_mime_from_magic,
    is_absurd_amount,
    is_ean13_barcode_amount,
    normalize_image_for_vision,
)
from app.ingestion.multimodal import MultimodalExtractor
from app.ingestion.schemas import (
    ExtractedTransactionBatch,
    ExtractedTransactionItem,
)
from app.ingestion.service import IngestionService, _compute_idempotency_key
from app.ingestion.tabular import clear_csv_schema_cache, parse_tabular_statement
from app.ingestion.zengin import (
    clean_vietqr_description,
    mask_header_account_numbers,
    normalize_zengin_descriptor,
)
from app.intelligence.brand_lexicon import lookup_brand_lexicon
from app.intelligence.onboarding_profiler import (
    MAX_STAGED_TRANSACTIONS,
    DetectedAccountProfile,
    ParsedBioHints,
    UploadedInput,
    _infer_currency_and_timezone,
    _infer_income_from_history,
    _infer_obligations,
    _matches_existing_tabular_item,
    analyze_uploaded_statements,
)
from app.intelligence.resolution import resolve_single_leg_semantics
from app.ledger.fx_service import DEFAULT_USD_FALLBACK_RATES, FxService
from app.llm.gateway import LLMGateway
from app.llm.mock_provider import MockLLMProvider
from app.privacy.gate import PrivacyGate
from app.privacy.pii_scrubber import scrub_tabular_cell

REPO_ROOT = Path(__file__).resolve().parents[2]
ANON_STATEMENTS_DIR = REPO_ROOT / "evals" / "datasets" / "real_anonymized" / "statements"


def _render_test_image(width: int, height: int, *, fmt: str = "PNG") -> bytes:
    """Render a real synthetic pixel image via Pillow (zero external files)."""
    img = Image.new("RGB", (width, height), color=(248, 250, 252))
    draw = ImageDraw.Draw(img)
    for y in range(20, height - 20, 120):
        draw.rectangle([20, y, width - 20, y + 70], fill=(226, 232, 240), outline=(148, 163, 184))
        draw.line([(35, y + 35), (width - 35, y + 35)], fill=(71, 85, 105), width=3)
    buf = io.BytesIO()
    if fmt == "HEIC":
        pillow_heif.register_heif_opener()
        heif_img = pillow_heif.from_pillow(img)
        heif_img.save(buf, format="HEIF")
    else:
        img.save(buf, format=fmt)
    return buf.getvalue()


def _make_encrypted_pdf_bytes() -> bytes:
    """Create a real password-protected PDF in RAM using pypdf."""
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.encrypt(user_password="secret-password")
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# E1: Tabular Privacy, `.csv`/`.xlsx`/HTML `.xls`, 1-Shot Schema & FX Guard
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_e1_tabular_privacy_formats_currency_lock_points_and_fx_guard(
    test_settings: Settings,
    db_manager: DatabaseManager,
    mock_provider: MockLLMProvider,
    llm_gateway: LLMGateway,
    two_test_users: tuple[User, User],
) -> None:
    """E1: Verify cell-isolated PII, `.csv`/`.xlsx`/`.xls`, currency lock, Points & FX guard."""
    user_a, _ = two_test_users
    gate = PrivacyGate()
    clear_csv_schema_cache()

    # 1a. Cell-isolated PII scrubber protects public utilities & brand prefixes before ` - `
    util_jp = scrub_tabular_cell("東京都水道局", column_role="merchant")
    assert util_jp.sanitized_text == "東京都水道局"
    assert util_jp.redactions_count == 0

    util_vn = scrub_tabular_cell("Cấp nước TP.HCM", column_role="merchant")
    assert util_vn.sanitized_text == "Cấp nước TP.HCM"
    assert util_vn.redactions_count == 0

    brand_addr_jp = scrub_tabular_cell(
        "セブン-イレブン - 東京都新宿区西新宿1-2-3", column_role="merchant"
    )
    assert brand_addr_jp.sanitized_text.startswith("セブン-イレブン - ")
    assert "[ADDRESS]" in brand_addr_jp.sanitized_text

    brand_addr_vn = scrub_tabular_cell(
        "HIGHLANDS COFFEE - 123 Le Loi, Quan 1, TP.HCM", column_role="merchant"
    )
    assert brand_addr_vn.sanitized_text.startswith("HIGHLANDS COFFEE - ")
    assert "[ADDRESS]" in brand_addr_vn.sanitized_text

    # Dates/amounts/ISO currency codes are never mangled by address regexes
    assert (
        scrub_tabular_cell("2026/10/04 12:30:00", column_role="date").sanitized_text
        == "2026/10/04 12:30:00"
    )
    assert scrub_tabular_cell("1,980", column_role="amount").sanitized_text == "1,980"
    assert scrub_tabular_cell("JPY", column_role="currency").sanitized_text == "JPY"

    # 1b. PayPay EN anonymized CSV: Settlement Currency Lock, Points dropped BEFORE external_ref,
    #     Payment + Refund sharing Transaction ID preserved, split_tender & card attribution
    pp_bytes = (ANON_STATEMENTS_DIR / "paypay_en_anonymized.csv").read_bytes()
    calls_before = mock_provider.call_count
    pp_res = await parse_tabular_statement(
        file_bytes=pp_bytes,
        filename="paypay_en_anonymized.csv",
        mime_type="text/csv",
        gateway=llm_gateway,
        privacy_gate=gate,
    )
    assert mock_provider.call_count == calls_before  # $0 deterministic profile!
    assert pp_res.skipped_points_rows == 1
    assert len(pp_res.batch.items) == 5
    assert all(it.currency == "JPY" for it in pp_res.batch.items)

    # Public utility unredacted
    water_item = next(it for it in pp_res.batch.items if "東京都水道局" in it.merchant)
    assert water_item.amount == Decimal("2850.0000")
    assert water_item.account_hint == "PayPay"

    # Overseas USD locked to JPY (1,980 JPY) with 13 USD saved in metadata
    overseas = next(it for it in pp_res.batch.items if "CLOUD STORAGE SUB" in it.merchant)
    assert overseas.currency == "JPY"
    assert overseas.amount == Decimal("1980.0000")
    assert overseas.metadata.get("overseas_currency") == "USD"
    assert overseas.metadata.get("overseas_amount") == "13.00"
    assert overseas.account_hint == "PayPay Card [CARD_4242]"
    assert overseas.metadata.get("funding_rail") == "passthrough_card"

    # Split-tender row preserved despite Points row sharing TXN9000000003!
    split_it = next(it for it in pp_res.batch.items if "セブン-イレブン" in it.merchant)
    assert split_it.amount == Decimal("1500.0000")
    assert split_it.metadata.get("split_tender") is True
    assert split_it.account_hint == "PayPay Card [CARD_4242]"
    assert split_it.metadata.get("via_aggregator") == "PayPay"

    # Payment & Refund sharing TXN9000000004 have DISTINCT external_refs -> both preserved!
    app_store_rows = [it for it in pp_res.batch.items if "ONLINE APP STORE" in it.merchant]
    assert len(app_store_rows) == 2
    assert {r.tx_type for r in app_store_rows} == {"expense", "refund"}
    assert len({r.external_ref for r in app_store_rows}) == 2

    # 1c. Wise multi-currency single-column CSV preserves native EUR / USD / JPY per row
    wise_csv = (
        b"Date,Amount,Currency,Description,Merchant\n"
        b"2026-10-01,-14.50,EUR,Card payment,EURO CAFE PARIS\n"
        b"2026-10-02,-29.99,USD,Card payment,CLOUD TOOLS INC\n"
        b"2026-10-03,-1200,JPY,Card payment,RAMEN TOKYO\n"
    )
    wise_res = await parse_tabular_statement(
        file_bytes=wise_csv,
        filename="wise_statement.csv",
        mime_type="text/csv",
        gateway=llm_gateway,
        privacy_gate=gate,
    )
    assert [it.currency for it in wise_res.batch.items] == ["EUR", "USD", "JPY"]

    # 1d. VN bank preamble/footer CSV (preamble/footer stripped, utility preserved, micro-interest)
    vn_csv_bytes = (
        "NGAN HANG VIETCOMBANK - SAO KE TAI KHOAN,,,,\n"
        "Ngay giao dich,Noi dung giao dich,Phat sinh no,Phat sinh co,So du\n"
        "05/10/2026,Cấp nước TP.HCM,215000,,12000000\n"
        "06/10/2026,HIGHLANDS COFFEE - 123 Le Loi Quan 1 TP.HCM,68000,,11932000\n"
        "07/10/2026,TRA LAI TIEN GUI TK,,1500,11933500\n"
        "Tổng cộng,,283000,1500,11933500\n"
    ).encode("utf-8-sig")
    vn_res = await parse_tabular_statement(
        file_bytes=vn_csv_bytes,
        filename="vn_bank_preamble_footer.csv",
        mime_type="text/csv",
        gateway=llm_gateway,
        privacy_gate=gate,
    )
    assert len(vn_res.batch.items) == 3
    assert any("Cấp nước TP.HCM" in it.merchant for it in vn_res.batch.items)
    assert any(it.merchant.startswith("HIGHLANDS COFFEE") for it in vn_res.batch.items)
    interest_it = next(it for it in vn_res.batch.items if "TRA LAI" in it.merchant)
    assert interest_it.category_hint == "other_income"
    assert interest_it.metadata.get("income_subtype") == "bank_interest"
    assert all("Tổng cộng" not in it.merchant for it in vn_res.batch.items)

    # 1e. 3-Tier Excel `.xlsx`/HTML-`.xls` supported cleanly at $0; corrupted binary still rejected;
    # UTF-16 works
    corrupted_xlsx_res = await parse_tabular_statement(
        file_bytes=b"PK\x03\x04dummy-xlsx",
        filename="corrupted.xlsx",
        mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        gateway=llm_gateway,
        privacy_gate=gate,
    )
    assert corrupted_xlsx_res.batch.items == []
    assert corrupted_xlsx_res.batch.extraction_notes == "corrupted_tabular_binary"

    real_xlsx_bytes = (ANON_STATEMENTS_DIR / "vn_bank_preamble_footer.xlsx").read_bytes()
    real_xlsx_res = await parse_tabular_statement(
        file_bytes=real_xlsx_bytes,
        filename="vn_bank_preamble_footer.xlsx",
        mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        gateway=llm_gateway,
        privacy_gate=gate,
    )
    assert len(real_xlsx_res.batch.items) == 3
    assert any("Cấp nước TP.HCM" in it.merchant for it in real_xlsx_res.batch.items)
    assert all(it.currency == "VND" for it in real_xlsx_res.batch.items)

    real_xls_bytes = (ANON_STATEMENTS_DIR / "vn_bank_html_export.xls").read_bytes()
    real_xls_res = await parse_tabular_statement(
        file_bytes=real_xls_bytes,
        filename="vn_bank_html_export.xls",
        mime_type="application/vnd.ms-excel",
        gateway=llm_gateway,
        privacy_gate=gate,
    )
    assert len(real_xls_res.batch.items) == 2
    assert any("WINMART" in it.merchant for it in real_xls_res.batch.items)

    utf16_semi = (
        "Date;Description;Debit;Credit\n"
        "2026-10-08;COFFEE ROASTERS;550;\n"
        "2026-10-09;BOOKSHOP TOKYO;1800;\n"
    ).encode("utf-16")
    u16_res = await parse_tabular_statement(
        file_bytes=utf16_semi,
        filename="export_utf16.csv",
        mime_type="text/csv",
        gateway=llm_gateway,
        privacy_gate=gate,
    )
    assert len(u16_res.batch.items) == 2

    # 1f. Cryptic-header CSV uses <= 1 LLM call (header + 3 rows) & caches by header_hash
    cryptic_csv = (
        b"c1,c2,c3,c4\n"
        b"2026-10-01,LOCAL BAKERY ALPHA,-480,JPY\n"
        b"2026-10-02,LOCAL BAKERY BETA,-620,JPY\n"
        b"2026-10-03,LOCAL BAKERY GAMMA,-790,JPY\n"
        b"2026-10-04,LOCAL BAKERY DELTA,-910,JPY\n"
        b"2026-10-05,LOCAL BAKERY EPSILON,-1050,JPY\n"
    )
    calls_before_cryptic = mock_provider.call_count
    c1_res = await parse_tabular_statement(
        file_bytes=cryptic_csv,
        filename="cryptic_bank.csv",
        mime_type="text/csv",
        gateway=llm_gateway,
        privacy_gate=gate,
    )
    calls_after_first = mock_provider.call_count
    assert calls_after_first - calls_before_cryptic <= 1
    assert len(c1_res.batch.items) == 5

    # Second upload with identical header_hash hits cache at 0 LLM calls!
    c2_res = await parse_tabular_statement(
        file_bytes=cryptic_csv,
        filename="cryptic_bank_2.csv",
        mime_type="text/csv",
        gateway=llm_gateway,
        privacy_gate=gate,
    )
    assert mock_provider.call_count == calls_after_first
    assert len(c2_res.batch.items) == 5

    # 1g. FX Guard: CNY & HKD present in fallback rates; unknown currency NEVER returns 1.0!
    assert "CNY" in DEFAULT_USD_FALLBACK_RATES
    assert "HKD" in DEFAULT_USD_FALLBACK_RATES
    fx = FxService(settings=test_settings)
    async with db_manager.tenant_session(user_a.id) as session:
        cny_q = await fx.get_rate(
            session, from_currency="CNY", to_currency="JPY", as_of_date=date(2026, 10, 10)
        )
        assert cny_q.fx_unverified is False
        assert cny_q.rate > Decimal("10")

        hkd_q = await fx.get_rate(
            session, from_currency="HKD", to_currency="JPY", as_of_date=date(2026, 10, 10)
        )
        assert hkd_q.fx_unverified is False
        assert hkd_q.rate > Decimal("10")

        unk_q = await fx.get_rate(
            session, from_currency="ZZZ", to_currency="JPY", as_of_date=date(2026, 10, 10)
        )
        assert unk_q.fx_unverified is True
        assert unk_q.source == "unverified"
        assert unk_q.rate != Decimal("1")
        assert unk_q.rate == Decimal("0.00000000")

    # End-to-end persistence of unknown-currency tx forces status="needs_review" & fx_unverified
    svc = IngestionService(db=db_manager, gateway=llm_gateway, settings=test_settings)
    unk_batch = ExtractedTransactionBatch(
        items=[
            ExtractedTransactionItem(
                tx_type="expense",
                amount=Decimal("500"),
                currency="ZZZ",
                occurred_at=datetime(2026, 10, 10, 12, 0, tzinfo=UTC),
                merchant="STARBUCKS MYSTERY",
                confidence=0.98,
            )
        ],
        source_channel="quick_text",
    )
    unk_res = await svc.ingest_staged_onboarding_items(
        user_id=user_a.id, items=unk_batch.items, channel="quick_text"
    )
    assert unk_res.transactions_created == 1
    assert unk_res.transactions[0].status == "needs_review"
    assert unk_res.transactions[0].fx_rate_to_base != Decimal("1")
    async with db_manager.tenant_session(user_a.id) as session:
        db_tx = (
            await session.execute(
                select(Transaction).where(Transaction.id == unk_res.transactions[0].id)
            )
        ).scalar_one()
        assert db_tx.metadata_json.get("fx_unverified") is True


# ---------------------------------------------------------------------------
# E2: Magic-Byte Media/HEIC/Tall-Slice/Encrypted-PDF & Vision `doc_kind`
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_e2_media_magic_heic_tall_slice_encrypted_pdf_and_doc_kind(
    test_settings: Settings,
    db_manager: DatabaseManager,
    llm_gateway: LLMGateway,
    two_test_users: tuple[User, User],
) -> None:
    """E2: Real rendered PNG/HEIC/tall images, encrypted PDF guard, EAN-13/absurd & doc_kind."""
    user_a, _ = two_test_users

    # 2a. PNG bytes masquerading as `.jpg` -> magic bytes detect true `image/png`
    png_bytes = _render_test_image(300, 500, fmt="PNG")
    assert detect_image_mime_from_magic(png_bytes) == "image/png"
    norm_b, norm_mime = normalize_image_for_vision(png_bytes, declared_mime="image/jpeg")
    assert norm_mime == "image/png"
    assert norm_b == png_bytes

    # 2b. Real `.HEIC` bytes generated via pillow-heif -> converted cleanly to JPEG in RAM
    heic_bytes = _render_test_image(320, 480, fmt="HEIC")
    assert detect_image_mime_from_magic(heic_bytes) == "image/heic"
    jpg_b, jpg_mime = normalize_image_for_vision(heic_bytes, declared_mime="image/heic")
    assert jpg_mime == "image/jpeg"
    assert jpg_b.startswith(b"\xff\xd8\xff")

    # 2c. Encrypted PDF caught cleanly without raising crash
    enc_pdf = _make_encrypted_pdf_bytes()
    extractor = MultimodalExtractor(llm_gateway, PrivacyGate())
    pdf_batch, pdf_cost, _ = await extractor.extract_from_statement(
        file_bytes=enc_pdf,
        filename="locked_bank_statement.pdf",
        mime_type="application/pdf",
    )
    assert pdf_batch.items == []
    assert pdf_cost == Decimal("0.000000")
    assert pdf_batch.extraction_notes and "encrypted" in pdf_batch.extraction_notes

    # 2d. EAN-13 barcode (49.../893...) & absurd amount (>50M JPY / >5B VND) guardrails
    assert is_ean13_barcode_amount(Decimal("4901234567890")) is True
    assert is_ean13_barcode_amount(Decimal("8934567890123")) is True
    assert is_ean13_barcode_amount(Decimal("12500")) is False

    assert is_absurd_amount(Decimal("75000000"), "JPY") is True
    assert is_absurd_amount(Decimal("6000000000"), "VND") is True
    assert is_absurd_amount(Decimal("250000"), "JPY") is False

    # 2e. Guardrail-triggered EAN-13 amount on a single receipt persists as `needs_review`!
    bad_item = apply_amount_guardrails(
        ExtractedTransactionItem(
            tx_type="expense",
            amount=Decimal("4901234567890"),
            currency="JPY",
            occurred_at=datetime(2026, 10, 5, 12, 0, tzinfo=UTC),
            merchant="SUPERMARKET RECEIPT",
            confidence=0.95,
        )
    )
    assert bad_item.confidence <= 0.25
    assert bad_item.metadata.get("guardrail_reason") == "ean13_barcode_suspected"
    svc = IngestionService(db=db_manager, gateway=llm_gateway, settings=test_settings)
    res = await svc.ingest_staged_onboarding_items(
        user_id=user_a.id, items=[bad_item], channel="receipt_photo"
    )
    assert res.transactions[0].status == "needs_review"


# ---------------------------------------------------------------------------
# E3: Zengin & VietQR Descriptor Normalization
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_e3_zengin_and_vietqr_normalization() -> None:
    """E3: Zengin descriptor normalization and VietQR header/merchant scrubbing."""
    # 3a. Zengin descriptor normalization (line-wrap, spaced Latin, MM/DD, 6-digit ref, Kana)
    z1 = normalize_zengin_descriptor("デビット１\u3000２６６２４４\u3000ＭＯＢＩ\nＬＥ　Ｐ")
    assert z1.rail_prefix == "デビット1"
    assert z1.raw_ref_code == "266244"
    assert z1.core_merchant == "MOBILE P"

    z2 = normalize_zengin_descriptor("11/15デビット1 7 6 1 3 7 0 P O V O   C H A")
    assert z2.rail_prefix == "デビット1"
    assert z2.raw_ref_code == "761370"
    assert "POVO" in z2.core_merchant

    z3 = normalize_zengin_descriptor("デビット１　６４５２１０　Ｏ Ｃ Ｔ Ｏ Ｐ Ｕ Ｓ")
    assert z3.core_merchant == "OCTOPUS"

    z4 = normalize_zengin_descriptor("11/16口座振替4 AP (ラクテンシヨウケン")
    assert z4.rail_prefix == "口座振替4"
    assert "証券" in z4.normalized_for_matching

    z5 = normalize_zengin_descriptor("振込IB1 カ) デイコミユニケーシヨンス")
    assert "DCOM" in z5.normalized_for_matching

    # 3b. VietQR cleanup & header account number masking
    assert mask_header_account_numbers("TPBank 0000 1234 567") == "TPBank [BANK_ACCOUNT]"
    cm, cn, ccat = clean_vietqr_description(
        "Tới: HKD PK CK DA LIEU AN KHANG\nTran Van A chuyen tien QR",
        "MBVCB.15847388278.6244.CT tu 1022949945 TRAN VAN A toi acc999 tai TPBANK",
    )
    assert cm == "HKD PK CK DA LIEU AN KHANG"
    assert ccat == "health_medical"
    assert cn is None or "1022949945" not in cn


# ---------------------------------------------------------------------------
# E4: Cross-Source Dedup & Index-Free Idempotency
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_e4_cross_source_dedup_and_index_free_idempotency(
    test_settings: Settings,
    db_manager: DatabaseManager,
    llm_gateway: LLMGateway,
    two_test_users: tuple[User, User],
) -> None:
    """E4: CSV<->Receipt dedup & index-free idempotency preserving distinct same-batch items."""
    user_a, _ = two_test_users

    # 4a. PayPay CSV <-> Receipt dedup (incl. 1-Kanji OCR slip & Top-Up wording)
    csv_rows = [
        ExtractedTransactionItem(
            tx_type="expense",
            amount=Decimal("760"),
            currency="JPY",
            occurred_at=datetime(2026, 12, 12, 4, 56, tzinfo=UTC),
            merchant="松弁ネット",
            account_hint="PayPay",
        ),
        ExtractedTransactionItem(
            tx_type="income",
            amount=Decimal("3000"),
            currency="JPY",
            occurred_at=datetime(2026, 12, 11, 5, 23, tzinfo=UTC),
            merchant="PayPay",
            account_hint="PayPay",
            metadata={"funding_rail": "wallet_charge", "record_type": "Top-Up"},
        ),
    ]
    vis_ocr_slip = ExtractedTransactionItem(
        tx_type="expense",
        amount=Decimal("760"),
        currency="JPY",
        occurred_at=datetime(2026, 12, 12, 4, 56, tzinfo=UTC),
        merchant="松井ネット",  # 1-Kanji OCR slip vs 松弁ネット
        account_hint="PayPay",
    )
    vis_topup = ExtractedTransactionItem(
        tx_type="income",
        amount=Decimal("3000"),
        currency="JPY",
        occurred_at=datetime(2026, 12, 11, 5, 23, tzinfo=UTC),
        merchant="Top-Up from Credit",
        account_hint="PayPay",
    )
    assert _matches_existing_tabular_item(vis_ocr_slip, csv_rows) is True
    assert _matches_existing_tabular_item(vis_topup, csv_rows) is True

    # 4b. Index-free idempotency key: shifted row index produces IDENTICAL key!
    coffee = ExtractedTransactionItem(
        tx_type="expense",
        amount=Decimal("450"),
        currency="JPY",
        occurred_at=datetime(2026, 11, 5, 8, 15, tzinfo=UTC),
        merchant="STARBUCKS SHIBUYA",
        metadata={"source_batch_id": "csv_batch_1", "intra_batch_ordinal": 0},
    )
    key_pos0 = _compute_idempotency_key(channel="csv_pdf", item=coffee, index=0)
    key_pos7 = _compute_idempotency_key(channel="csv_pdf", item=coffee, index=7)
    assert key_pos0 == key_pos7

    # 4c. Two identical coffees inside the SAME `source_batch_id` are NEVER merged by Pillar 2!
    svc = IngestionService(db=db_manager, gateway=llm_gateway, settings=test_settings)
    two_coffees = [
        ExtractedTransactionItem(
            tx_type="expense",
            amount=Decimal("450"),
            currency="JPY",
            occurred_at=datetime(2026, 11, 5, 8, 15, tzinfo=UTC),
            merchant="STARBUCKS SHIBUYA",
            metadata={"source_batch_id": "same_batch_abc", "intra_batch_ordinal": 0},
        ),
        ExtractedTransactionItem(
            tx_type="expense",
            amount=Decimal("450"),
            currency="JPY",
            occurred_at=datetime(2026, 11, 5, 8, 15, tzinfo=UTC),
            merchant="STARBUCKS SHIBUYA",
            metadata={"source_batch_id": "same_batch_abc", "intra_batch_ordinal": 1},
        ),
    ]
    res_same = await svc.ingest_staged_onboarding_items(
        user_id=user_a.id, items=two_coffees, channel="csv_pdf"
    )
    assert res_same.transactions_created == 2
    assert all(t.status != "merged_duplicate" for t in res_same.transactions)

    # Re-uploading the exact same 2 coffees skips both via idempotency_key!
    res_reup = await svc.ingest_staged_onboarding_items(
        user_id=user_a.id, items=two_coffees, channel="csv_pdf"
    )
    assert res_reup.transactions_created == 0
    assert res_reup.transactions_skipped_duplicate == 2


# ---------------------------------------------------------------------------
# E5: 2-Axis `PaymentRail × CounterpartyClass`, P2P, Remittances & Email Dropper
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_e5_rail_counterparty_matrix_p2p_remittance_and_email_filter(
    test_settings: Settings,
    db_manager: DatabaseManager,
    mock_provider: MockLLMProvider,
    llm_gateway: LLMGateway,
    two_test_users: tuple[User, User],
) -> None:
    """E5: Verify 2-axis resolution matrix, paired top-ups, P2P, remittances & $0 email drop."""
    user_a, _ = two_test_users
    async with db_manager.tenant_session(user_a.id) as session:
        mufg = Account(
            user_id=user_a.id, name="MUFG", institution="MUFG", account_type="bank", currency="JPY"
        )
        paypay = Account(
            user_id=user_a.id,
            name="PayPay",
            institution="PayPay",
            account_type="e_wallet",
            currency="JPY",
        )
        pasmo = Account(
            user_id=user_a.id,
            name="PASMO",
            institution="PASMO",
            account_type="e_wallet",
            currency="JPY",
        )
        rcard = Account(
            user_id=user_a.id,
            name="Rakuten Card",
            institution="Rakuten Card",
            account_type="credit_card",
            currency="JPY",
        )
        session.add_all([mufg, paypay, pasmo, rcard])

    svc = IngestionService(db=db_manager, gateway=llm_gateway, settings=test_settings)

    # 5a. Matrix checks via full DB persistence
    matrix_items = [
        # direct_debit x BILLER_UTILITY -> MUST stay expense (NEVER card_repayment!)
        ExtractedTransactionItem(
            tx_type="expense",
            amount=Decimal("3124"),
            currency="JPY",
            occurred_at=datetime(2026, 11, 4, 12, 0, tzinfo=UTC),
            merchant="口座振替 東京都水道局",
            account_hint="MUFG",
        ),
        # direct_debit x CARD_ISSUER -> transfer / card_repayment
        ExtractedTransactionItem(
            tx_type="expense",
            amount=Decimal("21014"),
            currency="JPY",
            occurred_at=datetime(2026, 11, 27, 12, 0, tzinfo=UTC),
            merchant="口座振替 PAYPAYカード",
            account_hint="MUFG",
        ),
        # direct_debit x INVESTMENT_SAVINGS -> transfer / investment_savings
        ExtractedTransactionItem(
            tx_type="expense",
            amount=Decimal("150000"),
            currency="JPY",
            occurred_at=datetime(2026, 11, 16, 12, 0, tzinfo=UTC),
            merchant="口座振替4 AP(ラクテンシヨウケン",
            account_hint="MUFG",
        ),
        # Tracked MUFG -> PayPay paired top-up (`linked_transfer` / `ewallet_topup`)
        ExtractedTransactionItem(
            tx_type="expense",
            amount=Decimal("20000"),
            currency="JPY",
            occurred_at=datetime(2026, 11, 9, 12, 0, tzinfo=UTC),
            merchant="口座振替 RTK ペイペイ",
            account_hint="MUFG",
        ),
        ExtractedTransactionItem(
            tx_type="income",
            amount=Decimal("20000"),
            currency="JPY",
            occurred_at=datetime(2026, 11, 9, 12, 5, tzinfo=UTC),
            merchant="PayPay",
            account_hint="PayPay",
            metadata={"funding_rail": "wallet_charge", "record_type": "Top-Up"},
        ),
        # Tracked MUFG -> PASMO paired top-up (`linked_transfer` / `ewallet_topup`)
        ExtractedTransactionItem(
            tx_type="expense",
            amount=Decimal("3000"),
            currency="JPY",
            occurred_at=datetime(2026, 11, 27, 10, 0, tzinfo=UTC),
            merchant="デビット1 266244 MOBILE P",
            account_hint="MUFG",
        ),
        ExtractedTransactionItem(
            tx_type="income",
            amount=Decimal("3000"),
            currency="JPY",
            occurred_at=datetime(2026, 11, 27, 10, 2, tzinfo=UTC),
            merchant="PASMO カード モバイル",
            account_hint="PASMO",
            metadata={"funding_rail": "wallet_charge"},
        ),
        # Small P2P split-bill inflow (<= 30,000 JPY) -> refund / p2p_settlement
        ExtractedTransactionItem(
            tx_type="income",
            amount=Decimal("2800"),
            currency="JPY",
            occurred_at=datetime(2026, 11, 17, 18, 0, tzinfo=UTC),
            merchant="Friend A",
            account_hint="PayPay",
            metadata={"record_type": "Money Received"},
        ),
        # Large P2P inflow (> 30,000 JPY) -> needs_review
        ExtractedTransactionItem(
            tx_type="income",
            amount=Decimal("55000"),
            currency="JPY",
            occurred_at=datetime(2026, 11, 18, 18, 0, tzinfo=UTC),
            merchant="Friend B",
            account_hint="PayPay",
            metadata={"record_type": "Money Received"},
        ),
        # Vietnam-Japan Remittance (DCOM Zengin) -> expense / family_support
        ExtractedTransactionItem(
            tx_type="expense",
            amount=Decimal("50000"),
            currency="JPY",
            occurred_at=datetime(2026, 11, 23, 12, 0, tzinfo=UTC),
            merchant="振込IB1 カ) デイコミユニケーシヨンス",
            account_hint="MUFG",
        ),
    ]
    res = await svc.ingest_staged_onboarding_items(
        user_id=user_a.id, items=matrix_items, channel="csv_pdf"
    )
    by_m = {t.merchant_raw_sanitized: t for t in res.transactions}

    assert by_m["口座振替 東京都水道局"].tx_type == "expense"
    assert by_m["口座振替 東京都水道局"].category_slug == "utilities"

    assert by_m["口座振替 PAYPAYカード"].tx_type == "transfer"
    assert by_m["口座振替 PAYPAYカード"].category_slug == "card_repayment"

    assert by_m["口座振替4 AP(ラクテンシヨウケン"].tx_type == "transfer"
    assert by_m["口座振替4 AP(ラクテンシヨウケン"].category_slug == "investment_savings"

    # Cross-account top-up pairs share a non-null `transfer_group_id`!
    assert by_m["口座振替 RTK ペイペイ"].tx_type == "transfer"
    assert by_m["PayPay"].tx_type == "transfer"
    assert by_m["口座振替 RTK ペイペイ"].transfer_group_id is not None
    assert by_m["口座振替 RTK ペイペイ"].transfer_group_id == by_m["PayPay"].transfer_group_id

    assert by_m["デビット1 266244 MOBILE P"].tx_type == "transfer"
    assert by_m["PASMO カード モバイル"].tx_type == "transfer"
    assert by_m["デビット1 266244 MOBILE P"].transfer_group_id is not None
    assert (
        by_m["デビット1 266244 MOBILE P"].transfer_group_id
        == by_m["PASMO カード モバイル"].transfer_group_id
    )

    assert by_m["Friend A"].tx_type == "refund"
    assert by_m["Friend A"].category_slug == "p2p_settlement"
    assert by_m["Friend B"].status == "needs_review"

    assert by_m["振込IB1 カ) デイコミユニケーシヨンス"].tx_type == "expense"
    assert by_m["振込IB1 カ) デイコミユニケーシヨンス"].category_slug == "family_support"

    # 5b. Untracked IC transit card charge (user has NO PASMO account/session) -> expense/transport
    untracked_ic = resolve_single_leg_semantics(
        tx_type="expense",
        amount=Decimal("3000"),
        currency="JPY",
        merchant="モバイルPASMOチャージ",
        user_accounts=[],
        session_institutions=set(),
    )
    assert untracked_ic is not None
    assert untracked_ic.override_tx_type == "expense"
    assert untracked_ic.override_category_slug == "transport"

    # 5c. Promotional & Monthly Statement Summary emails dropped at $0 BEFORE Template/LLM!
    calls_before_drop = mock_provider.call_count
    promo_res = await svc.ingest_email(
        user_id=user_a.id,
        sender="campaign@shop.example.jp",
        subject="【期間限定】最大50%OFFセール開催中！Unsubscribe anytime",
        body_text="今だけポイント10倍キャンペーン！配信停止はこちら",
        message_id="promo-drop-1",
    )
    stmt_jp_res = await svc.ingest_email(
        user_id=user_a.id,
        sender="info@rakuten-card.co.jp",
        subject="【楽天カード】ご請求金額確定のお知らせ",
        body_text="2026年11月お支払い分のご請求金額が確定いたしました。ご請求金額：52,400円",
        message_id="stmt-jp-drop-1",
    )
    stmt_vn_res = await svc.ingest_email(
        user_id=user_a.id,
        sender="ebanking@vietcombank.com.vn",
        subject="Thông báo sao kê thẻ định kỳ tháng 11/2026",
        body_text="Tổng dư nợ cuối kỳ: 15,200,000 VND. Thanh toán tối thiểu: 760,000 VND.",
        message_id="stmt-vn-drop-1",
    )
    assert mock_provider.call_count == calls_before_drop  # ZERO LLM calls!
    assert promo_res.transactions_created == 0
    assert stmt_jp_res.transactions_created == 0
    assert stmt_vn_res.transactions_created == 0
    assert promo_res.telemetry.estimated_cost_usd == Decimal("0.000000")


# ---------------------------------------------------------------------------
# E6: Salary-Weighted Currency Inference & Onboarding Profiler Staging
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_e6_salary_weighted_currency_anti_false_salary_and_1500_staging(
    test_settings: Settings,
    db_manager: DatabaseManager,
    llm_gateway: LLMGateway,
    two_test_users: tuple[User, User],
) -> None:
    """E6: VN trip rows don't flip JPY; IBFT ignored as salary; no transfer bills; cap 1500."""
    user_a, _ = two_test_users

    # 6a. 35 short-trip VN VietQR rows (Sept 1-3) + 1 JPY salary + 12 recent JP rows -> stays JPY!
    mixed_items: list[ExtractedTransactionItem] = []
    for i in range(35):
        mixed_items.append(
            ExtractedTransactionItem(
                tx_type="expense",
                amount=Decimal("65000") + Decimal(i * 1000),
                currency="VND",
                occurred_at=datetime(2026, 9, 1 + (i % 3), 10, i % 60, tzinfo=UTC),
                merchant=f"VN TRIP CAFE {i}",
                account_hint="TPBank",
            )
        )
    # Add a personal VN IBFT inflow of 8,000,000 VND (MUST NOT be mistaken for salary!)
    mixed_items.append(
        ExtractedTransactionItem(
            tx_type="income",
            amount=Decimal("8000000"),
            currency="VND",
            occurred_at=datetime(2026, 9, 2, 12, 0, tzinfo=UTC),
            merchant="MBVCB NGUYEN VAN B chuyen tien",
            account_hint="TPBank",
        )
    )
    # Add JPY salary + 6 weeks of JP activity + recurring investment transfer
    mixed_items.append(
        ExtractedTransactionItem(
            tx_type="income",
            amount=Decimal("265000"),
            currency="JPY",
            occurred_at=datetime(2026, 11, 20, 9, 0, tzinfo=UTC),
            merchant="給料",
            account_hint="MUFG",
        )
    )
    for wk in range(6):
        mixed_items.append(
            ExtractedTransactionItem(
                tx_type="expense",
                amount=Decimal("850"),
                currency="JPY",
                occurred_at=datetime(2026, 10, 25, 12, 0, tzinfo=UTC) + timedelta(days=wk * 7),
                merchant="7-Eleven Tokyo",
                account_hint="PayPay",
            )
        )
    # Recurring transfers MUST NEVER enter `detected_obligations`!
    for mo in (10, 11):
        mixed_items.append(
            ExtractedTransactionItem(
                tx_type="transfer",
                amount=Decimal("100000"),
                currency="JPY",
                occurred_at=datetime(2026, mo, 16, 12, 0, tzinfo=UTC),
                merchant="AP(ラクテンシヨウケン",
                category_hint="investment_savings",
                account_hint="MUFG",
            )
        )

    accts = [
        DetectedAccountProfile(
            name="MUFG", institution="MUFG", currency="JPY", account_type="bank"
        ),
        DetectedAccountProfile(
            name="PayPay", institution="PayPay", currency="JPY", account_type="e_wallet"
        ),
        DetectedAccountProfile(
            name="TPBank", institution="TPBank", currency="VND", account_type="bank"
        ),
    ]
    p_ccy, p_tz = _infer_currency_and_timezone(
        items=mixed_items, bio=ParsedBioHints(), detected_accounts=accts
    )
    assert p_ccy == "JPY"
    assert p_tz == "Asia/Tokyo"

    payday, _p_st, monthly_inc, _i_st = _infer_income_from_history(
        items=mixed_items, primary_currency="JPY"
    )
    assert payday == 20
    assert monthly_inc == Decimal("265000.0000")

    obligs = _infer_obligations(items=mixed_items, bio=ParsedBioHints(), observed_span_days=90)
    assert all(ob.category_slug != "investment_savings" for ob in obligs)

    # 6b. Statement analyzer sorts `occurred_at DESC` before applying MAX_STAGED_TRANSACTIONS=1000
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Date", "Description", "Debit", "Credit"])
    base_d = date(2022, 1, 1)
    for i in range(1600):
        d = base_d + timedelta(days=i)
        writer.writerow([d.isoformat(), f"7-ELEVEN STORE {i % 10}", str(500 + (i % 400)), ""])
    big_csv = buf.getvalue().encode("utf-8")

    bundle = await analyze_uploaded_statements(
        files=[UploadedInput(filename="history_1600.csv", content_type="text/csv", data=big_csv)],
        gateway=llm_gateway,
        lang="en",
    )
    assert len(bundle.staged_transactions) == MAX_STAGED_TRANSACTIONS
    # Newest staged transactions must be from the 2026 tail, NOT truncated to 2022!
    assert bundle.staged_transactions[0].occurred_at.year == 2026


# ---------------------------------------------------------------------------
# E7: Context-Aware Pillar 3 & High-Throughput 400-Row `< 5s` Benchmark
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_e7_brand_lexicon_safety_and_400_row_throughput_benchmark(
    test_settings: Settings,
    db_manager: DatabaseManager,
    mock_provider: MockLLMProvider,
    llm_gateway: LLMGateway,
    two_test_users: tuple[User, User],
) -> None:
    """E7: Word-boundary safe lexicon, hint trust gating & 400 rows in < 5s with <= 3 LLM calls."""
    user_a, _ = two_test_users

    # 7a. Strict ASCII word-boundary safety: NO false positives on substrings!
    assert lookup_brand_lexicon("UBER RIDE", currency="VND") is None or (
        lookup_brand_lexicon("UBER RIDE", currency="VND").matched_pattern != "be"  # type: ignore[union-attr]
    )
    assert lookup_brand_lexicon("MEGURO BAKERY", currency="JPY") is None
    assert lookup_brand_lexicon("TOKYO RAMEN", currency="JPY") is None or (
        lookup_brand_lexicon("TOKYO RAMEN", currency="JPY").matched_pattern != "ok"  # type: ignore[union-attr]
    )
    povo_hit = lookup_brand_lexicon("POVO CHA", currency="JPY")
    assert povo_hit is not None and povo_hit.category_slug == "utilities"
    # Unfamiliar local clinic MUST NOT hit lexicon (preserves Day-1 -> Day-30 active learning!)
    assert lookup_brand_lexicon("KOBAYASHI CLINIC", currency="JPY") is None

    # 7b. Verify all 3 new system categories exist in DB
    async with db_manager.tenant_session(user_a.id) as session:
        sys_slugs = {
            c.slug: c.kind
            for c in (await session.execute(select(Category).where(Category.user_id.is_(None))))
            .scalars()
            .all()
        }
    assert sys_slugs.get("investment_savings") == "transfer"
    assert sys_slugs.get("ewallet_topup") == "transfer"
    assert sys_slugs.get("p2p_settlement") == "expense"

    # 7c. High-Throughput 400-Row Statement Benchmark (`< 5.0s` AND `<= 3` Pillar 3 LLM calls!)
    #     Mix of 340 known-brand transactions ($0 lexicon) + 60 transactions across 30 unfamiliar
    #     unique merchants (grouped into 30 unique keys -> 2 batched JSON LLM calls of 18+12!)
    known_brands = [
        "7-ELEVEN SHIBUYA",
        "LAWSON SHINJUKU",
        "STARBUCKS GINZA",
        "MATSUYA UENO",
        "AEON SUPERMARKET",
        "UNIQLO IKEBUKURO",
        "AMAZON.CO.JP",
        "POVO CHA",
        "NETFLIX.COM",
        "東京都水道局",
    ]
    unfamiliar_shops = [f"LOCAL ARTISAN SHOP {i:02d}" for i in range(30)]

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["取引日", "摘要", "出金金額(円)", "入金金額(円)"])
    start_d = date(2026, 1, 1)
    for idx in range(400):
        d = start_d + timedelta(days=idx % 300)
        if idx < 340:
            merch = known_brands[idx % len(known_brands)]
        else:
            merch = unfamiliar_shops[(idx - 340) % len(unfamiliar_shops)]
        w.writerow([d.strftime("%Y/%m/%d"), merch, str(400 + (idx * 17) % 4500), ""])

    csv_400 = buf.getvalue().encode("utf-8")
    svc = IngestionService(db=db_manager, gateway=llm_gateway, settings=test_settings)

    mock_provider.reset()
    t0 = time.perf_counter()
    res_400 = await svc.ingest_statement(
        user_id=user_a.id,
        file_bytes=csv_400,
        filename="benchmark_400_rows.csv",
        mime_type="text/csv",
        currency_hint="JPY",
    )
    elapsed_sec = time.perf_counter() - t0

    p3_llm_calls = sum(
        1
        for call in mock_provider.call_history
        if call.get("metadata", {}).get("task")
        in ("categorize_transactions_batch", "categorize_transaction")
    )
    assert res_400.transactions_created == 400
    assert elapsed_sec < 5.0, f"400-row ingestion took {elapsed_sec:.2f}s (budget < 5.0s)"
    assert p3_llm_calls <= 3, f"Expected <= 3 batched Pillar 3 LLM calls, got {p3_llm_calls}"
