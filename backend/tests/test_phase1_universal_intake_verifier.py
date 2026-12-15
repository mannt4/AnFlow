"""Phase 1 Comprehensive Test Suite (ADR-001).

Verifies:
1. 3-Tier In-RAM Excel Reader (`python-calamine` multi-sheet selection, sparse OOXML without
   `[Content_Types].xml`, VN bank HTML-`.xls`, and corrupted binary rejection).
2. Persisted `tabular_schema_specs` PostgreSQL cache (survives in-memory cache clear at $0,
   strictly zero PII stored).
3. Deterministic `Decimal` `StatementVerifier` across all 8 adversarial cases (0.0% Silent
   Corruption Escape Rate, Same-Day Net Solver, Mode A/B/C, 3-Tier GREEN/AMBER/RED gating).
4. `pypdfium2` + `pdfplumber` Page Health Probe, local coordinate PII black-box redaction,
   In-RAM AES-256 encrypted PDF unlock flow via `/api/v1/agent/attachments/propose`,
   `finish_reason="length"` truncation auto-split, and Closed-Loop Page-Level Auto-Heal!
"""

from __future__ import annotations

import io
import json
import zipfile
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pypdfium2 as pdfium
import pytest
from httpx import AsyncClient
from PIL import Image, ImageDraw
from pypdf import PdfReader, PdfWriter
from sqlalchemy import delete, select

from app.core.database import DatabaseManager
from app.db.models import TabularSchemaSpecRecord, Transaction, User
from app.ingestion.pdf_engine import (
    PdfStatementEngine,
    probe_pdf_pages,
    render_redacted_pdf_page,
)
from app.ingestion.schemas import ExtractedTransactionItem
from app.ingestion.tabular import (
    clear_csv_schema_cache,
    parse_tabular_statement,
    read_excel_sheets,
    select_primary_statement_sheet,
)
from app.ingestion.verifier import verify_statement_extraction
from app.llm.gateway import LLMGateway
from app.llm.mock_provider import MockLLMProvider
from app.privacy.gate import PrivacyGate

REPO_ROOT = Path(__file__).resolve().parents[2]
ANON_STATEMENTS_DIR = REPO_ROOT / "evals" / "datasets" / "real_anonymized" / "statements"
ADV_VERIFIER_PATH = (
    REPO_ROOT / "evals" / "datasets" / "adversarial_ingestion" / "verifier_cases_v1.json"
)


async def _auth_headers(api_client: AsyncClient, user_id: Any) -> dict[str, str]:
    resp = await api_client.post(
        "/api/v1/auth/dev-token",
        headers={"X-User-Id": str(user_id)},
    )
    if resp.status_code == 200 and resp.json().get("access_token"):
        return {"Authorization": f"Bearer {resp.json()['access_token']}"}
    return {"X-User-Id": str(user_id)}


def _build_multisheet_xlsx() -> bytes:
    """Create a spec-compliant multi-sheet `.xlsx` (cover sheet + transactions sheet)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" '
            'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.'
            'spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.'
            'spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/worksheets/sheet2.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.'
            'spreadsheetml.worksheet+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/'
            'relationships/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            "<sheets>"
            '<sheet name="HuongDan" sheetId="1" r:id="rId1"/>'
            '<sheet name="SaoKe" sheetId="2" r:id="rId2"/>'
            "</sheets></workbook>",
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            'Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            'Target="worksheets/sheet2.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1"><c r="A1" t="inlineStr"><is><t>TECHCOMBANK GUIDE</t></is></c></row>'
            "</sheetData></worksheet>",
        )
        zf.writestr(
            "xl/worksheets/sheet2.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1">'
            '<c r="A1" t="inlineStr"><is><t>Ngày GD</t></is></c>'
            '<c r="B1" t="inlineStr"><is><t>Diễn giải</t></is></c>'
            '<c r="C1" t="inlineStr"><is><t>Ghi nợ</t></is></c>'
            '<c r="D1" t="inlineStr"><is><t>Ghi có</t></is></c>'
            '<c r="E1" t="inlineStr"><is><t>Số dư</t></is></c>'
            "</row>"
            '<row r="2">'
            '<c r="A2" t="inlineStr"><is><t>10/11/2026</t></is></c>'
            '<c r="B2" t="inlineStr"><is><t>GRAB FOOD HCMC</t></is></c>'
            '<c r="C2"><v>85000</v></c>'
            '<c r="E2"><v>9915000</v></c>'
            "</row>"
            '<row r="3">'
            '<c r="A3" t="inlineStr"><is><t>11/11/2026</t></is></c>'
            '<c r="B3" t="inlineStr"><is><t>BACH HOA XANH Q2</t></is></c>'
            '<c r="C3"><v>115000</v></c>'
            '<c r="E3"><v>9800000</v></c>'
            "</row>"
            "</sheetData></worksheet>",
        )
    return buf.getvalue()


def _build_two_page_clean_pdf() -> bytes:
    """Build a valid 2-page clean-text PDF with PII header + Chrome URL + aligned table."""
    page1_stream = "\n".join(
        [
            "BT /F1 10 Tf 40 765 Td (Account Holder: NGUYEN VAN TEST  Account No: 1234567890) Tj "
            "ET",
            "BT /F1 9 Tf 40 748 Td (https://entry11.bk.mufg.jp/ibg/dfw/APLIN/login) Tj ET",
            "BT /F1 9 Tf 45 700 Td (2026/11/01  7-ELEVEN SHIBUYA  1,200  98,800) Tj ET",
            "BT /F1 9 Tf 45 680 Td (2026/11/02  SALARY ACME JP  50,000  148,800) Tj ET",
            "BT /F1 9 Tf 45 660 Td (2026/11/03  YOSHINOYA SHINJUKU  1,000  147,800) Tj ET",
            "BT /F1 9 Tf 45 640 Td (2026/11/04  LAWSON TOKYO  2,000  145,800) Tj ET",
            "BT /F1 9 Tf 45 620 Td (2026/11/05  FAMILYMART  500  145,300) Tj ET",
            "BT /F1 9 Tf 45 600 Td (2026/11/06  DAISO  300  145,000) Tj ET",
        ]
    ).encode("latin-1")
    page2_stream = "\n".join(
        [
            "BT /F1 9 Tf 45 700 Td (2026/11/07  AMAZON JP  3,500  141,500) Tj ET",
            "BT /F1 9 Tf 45 680 Td (2026/11/08  UNIQLO GINZA  4,500  137,000) Tj ET",
            "BT /F1 9 Tf 45 660 Td (2026/11/09  TOKYO GAS  7,000  130,000) Tj ET",
        ]
    ).encode("latin-1")
    objs = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R 6 0 R] /Count 2 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << "
        b"/F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n",
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        f"5 0 obj\n<< /Length {len(page1_stream)} >>\nstream\n".encode("latin-1")
        + page1_stream
        + b"\nendstream\nendobj\n",
        b"6 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << "
        b"/F1 4 0 R >> >> /Contents 7 0 R >>\nendobj\n",
        f"7 0 obj\n<< /Length {len(page2_stream)} >>\nstream\n".encode("latin-1")
        + page2_stream
        + b"\nendstream\nendobj\n",
    ]
    buf = io.BytesIO()
    buf.write(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj in objs:
        offsets.append(buf.tell())
        buf.write(obj)
    xref_pos = buf.tell()
    buf.write(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("latin-1"))
    for off in offsets[1:]:
        buf.write(f"{off:010d} 00000 n \n".encode("latin-1"))
    buf.write(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "latin-1"
        )
    )
    return buf.getvalue()


def _build_scanned_two_page_pdf() -> bytes:
    imgs = []
    for p in range(2):
        img = Image.new("RGB", (600, 800), "white")
        draw = ImageDraw.Draw(img)
        draw.text((40, 40), f"SCANNED PAGE {p + 1}", fill="black")
        imgs.append(img)
    buf = io.BytesIO()
    imgs[0].save(buf, format="PDF", save_all=True, append_images=imgs[1:], resolution=150.0)
    return buf.getvalue()


def _encrypt_pdf(pdf_bytes: bytes, password: str) -> bytes:
    reader = PdfReader(io.BytesIO(pdf_bytes))
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)
    writer.encrypt(password, algorithm="AES-256")
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


@pytest.mark.asyncio
async def test_phase1_3tier_excel_and_multisheet_selection(
    llm_gateway: LLMGateway,
    mock_provider: MockLLMProvider,
) -> None:
    """3-Tier Excel reader handles standard multi-sheet .xlsx, sparse OOXML .xlsx, and HTML .xls at
    $0."""
    gate = PrivacyGate()
    clear_csv_schema_cache()
    calls_before = mock_provider.call_count

    # 1. Standard multi-sheet `.xlsx` (python-calamine + skip cover tab `HuongDan`)
    multi_bytes = _build_multisheet_xlsx()
    sheets = read_excel_sheets(multi_bytes)
    assert set(sheets.keys()) == {"HuongDan", "SaoKe"}
    selected = select_primary_statement_sheet(sheets)
    assert any("GRAB FOOD HCMC" in " ".join(r) for r in selected)

    res_multi = await parse_tabular_statement(
        file_bytes=multi_bytes,
        filename="techcombank_statement.xlsx",
        mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        currency_hint="VND",
        gateway=llm_gateway,
        privacy_gate=gate,
    )
    assert len(res_multi.batch.items) == 2
    assert res_multi.batch.items[0].amount == Decimal("85000.0000")
    assert res_multi.batch.items[1].amount == Decimal("115000.0000")
    assert res_multi.ending_balance == Decimal("9800000.0000")
    rec_multi = verify_statement_extraction(items=res_multi.batch.items)
    assert rec_multi.mode == "running_balance_chain"
    assert rec_multi.gate == "green"

    # 2. Real anonymized sparse OOXML `.xlsx` (missing [Content_Types].xml)
    res_sparse = await parse_tabular_statement(
        file_bytes=(ANON_STATEMENTS_DIR / "vn_bank_preamble_footer.xlsx").read_bytes(),
        filename="vn_bank_preamble_footer.xlsx",
        currency_hint="VND",
        gateway=llm_gateway,
        privacy_gate=gate,
    )
    assert len(res_sparse.batch.items) == 3
    assert verify_statement_extraction(items=res_sparse.batch.items).gate == "green"

    # 3. Real anonymized HTML-disguised `.xls`
    res_html = await parse_tabular_statement(
        file_bytes=(ANON_STATEMENTS_DIR / "vn_bank_html_export.xls").read_bytes(),
        filename="vn_bank_html_export.xls",
        currency_hint="VND",
        gateway=llm_gateway,
        privacy_gate=gate,
    )
    assert len(res_html.batch.items) == 2
    assert verify_statement_extraction(items=res_html.batch.items).gate == "green"
    assert mock_provider.call_count == calls_before  # All 3 Excel tiers solved at $0!


@pytest.mark.asyncio
async def test_phase1_persisted_tabular_schema_cache_survives_restart(
    db_manager: DatabaseManager,
    llm_gateway: LLMGateway,
    mock_provider: MockLLMProvider,
    two_test_users: tuple[User, User],
) -> None:
    """Unknown CSV schema triggers 1 LLM call, persists to DB, and survives cache clear."""
    user_a, _ = two_test_users
    gate = PrivacyGate()
    clear_csv_schema_cache()

    cryptic_csv = (
        b"ColAlpha,ColBeta,ColGamma,ColDelta\n"
        b"2026-11-01,MYSTERY STORE TOKYO,-1200,98800\n"
        b"2026-11-02,ANOTHER SHOP,-800,98000\n"
    )

    # Clean any prior persisted spec
    async with db_manager.tenant_session(user_a.id) as sess:
        await sess.execute(delete(TabularSchemaSpecRecord))
        await sess.flush()

    mock_provider.enqueue_response(
        {
            "date_col": 0,
            "merchant_cols": [1],
            "amount_col": 2,
            "balance_col": 3,
            "settlement_currency": "JPY",
            "date_dayfirst": False,
            "signed_positive_is_expense": False,
            "institution_hint": "LEAKED_BANK_NAME_MUST_NOT_PERSIST",
        }
    )
    calls_before = mock_provider.call_count
    async with db_manager.tenant_session(user_a.id) as sess:
        r1 = await parse_tabular_statement(
            file_bytes=cryptic_csv,
            filename="cryptic.csv",
            gateway=llm_gateway,
            privacy_gate=gate,
            db_session=sess,
        )
    assert len(r1.batch.items) == 2
    assert r1.extraction_tier == "llm"
    assert mock_provider.call_count == calls_before + 1

    # Simulate process restart by wiping in-memory dict!
    clear_csv_schema_cache()
    calls_after_first = mock_provider.call_count

    async with db_manager.tenant_session(user_a.id) as sess:
        r2 = await parse_tabular_statement(
            file_bytes=cryptic_csv,
            filename="cryptic.csv",
            gateway=llm_gateway,
            privacy_gate=gate,
            db_session=sess,
        )
        rec = (await sess.execute(select(TabularSchemaSpecRecord))).scalar_one()
        assert rec.hit_count >= 2
        assert rec.schema_spec_json.get("institution_hint") is None  # Strictly zero PII/hints

    assert len(r2.batch.items) == 2
    assert r2.extraction_tier == "template"
    assert mock_provider.call_count == calls_after_first  # $0 persisted DB cache hit!


def test_phase1_statement_verifier_all_8_adversarial_cases() -> None:
    """StatementVerifier passes 8/8 adversarial cases (0.0% Silent Corruption Escape Rate)."""
    data = json.loads(ADV_VERIFIER_PATH.read_text(encoding="utf-8"))
    for case in data["cases"]:
        items = []
        for i, r in enumerate(case["rows"]):
            meta: dict[str, Any] = {"page_number": r["page"]}
            if "running_balance" in r:
                meta["row_balance_after"] = r["running_balance"]
            items.append(
                ExtractedTransactionItem(
                    tx_type=r["tx_type"],
                    amount=Decimal(r["amount"]),
                    currency="JPY",
                    occurred_at=datetime.fromisoformat(r["date"]).replace(tzinfo=UTC),
                    merchant=f"Row {i + 1}",
                    metadata=meta,
                )
            )
        due = Decimal(case["statement_total_due"]) if "statement_total_due" in case else None
        rep = verify_statement_extraction(items=items, statement_total_due=due)
        assert rep.gate == case["expected_gate"], f"{case['id']}: got {rep}"
        assert rep.suspect_pages == case["expected_suspect_pages"], f"{case['id']}: got {rep}"


def test_phase1_pdf_probe_and_local_pii_visual_redaction() -> None:
    """PageHealthProbe routes clean vs scanned pages accurately; pypdfium2 masks PII bboxes."""
    clean_pdf = _build_two_page_clean_pdf()
    scanned_pdf = _build_scanned_two_page_pdf()

    clean_reports, _ = probe_pdf_pages(clean_pdf)
    assert len(clean_reports) == 2
    assert all(r.route != "visual_multimodal" for r in clean_reports)

    scan_reports, _ = probe_pdf_pages(scanned_pdf)
    assert len(scan_reports) == 2
    assert all(r.route == "visual_multimodal" for r in scan_reports)

    doc = pdfium.PdfDocument(clean_pdf)
    try:
        webp_bytes, redacted_count = render_redacted_pdf_page(doc, 0, dpi=150)
    finally:
        doc.close()
    assert webp_bytes.startswith(b"RIFF")
    assert redacted_count >= 2  # Account Holder banner + MUFG print URL masked solid black!


@pytest.mark.asyncio
async def test_phase1_closed_loop_auto_heal_defeats_silent_corruption(
    llm_gateway: LLMGateway,
    mock_provider: MockLLMProvider,
) -> None:
    """When clean-text drops a row on Page 2, StatementVerifier detects & heals Page 2."""
    clean_pdf = _build_two_page_clean_pdf()
    engine = PdfStatementEngine(llm_gateway, PrivacyGate())

    # Initial clean-text call (2 pages in 1 chunk) drops UNIQLO 4,500 on Page 2 -> balance breaks!
    mock_provider.enqueue_response(
        {
            "is_financial_document": True,
            "items": [
                {
                    "tx_type": "expense",
                    "amount": "1200",
                    "currency": "JPY",
                    "occurred_at": "2026-11-01T00:00:00+09:00",
                    "merchant": "7-ELEVEN",
                    "running_balance": "98800",
                    "page_number": 1,
                },
                {
                    "tx_type": "income",
                    "amount": "50000",
                    "currency": "JPY",
                    "occurred_at": "2026-11-02T00:00:00+09:00",
                    "merchant": "SALARY",
                    "running_balance": "148800",
                    "page_number": 1,
                },
                {
                    "tx_type": "expense",
                    "amount": "1000",
                    "currency": "JPY",
                    "occurred_at": "2026-11-03T00:00:00+09:00",
                    "merchant": "YOSHINOYA",
                    "running_balance": "147800",
                    "page_number": 1,
                },
                {
                    "tx_type": "expense",
                    "amount": "2000",
                    "currency": "JPY",
                    "occurred_at": "2026-11-04T00:00:00+09:00",
                    "merchant": "LAWSON",
                    "running_balance": "145800",
                    "page_number": 1,
                },
                {
                    "tx_type": "expense",
                    "amount": "500",
                    "currency": "JPY",
                    "occurred_at": "2026-11-05T00:00:00+09:00",
                    "merchant": "FAMILYMART",
                    "running_balance": "145300",
                    "page_number": 1,
                },
                {
                    "tx_type": "expense",
                    "amount": "300",
                    "currency": "JPY",
                    "occurred_at": "2026-11-06T00:00:00+09:00",
                    "merchant": "DAISO",
                    "running_balance": "145000",
                    "page_number": 1,
                },
                # Page 2 missing UNIQLO 4,500 -> balance jumps 145,000 -> 137,000 on 3,500 spend!
                {
                    "tx_type": "expense",
                    "amount": "3500",
                    "currency": "JPY",
                    "occurred_at": "2026-11-07T00:00:00+09:00",
                    "merchant": "AMAZON JP",
                    "running_balance": "137000",
                    "page_number": 2,
                },
                {
                    "tx_type": "expense",
                    "amount": "7000",
                    "currency": "JPY",
                    "occurred_at": "2026-11-09T00:00:00+09:00",
                    "merchant": "TOKYO GAS",
                    "running_balance": "130000",
                    "page_number": 2,
                },
            ],
        }
    )
    # Closed-loop auto-heal escalates ONLY Page 2 to Visual Multimodal -> returns full 3 Page-2
    # rows!
    mock_provider.enqueue_response(
        {
            "is_financial_document": True,
            "items": [
                {
                    "tx_type": "expense",
                    "amount": "3500",
                    "currency": "JPY",
                    "occurred_at": "2026-11-07T00:00:00+09:00",
                    "merchant": "AMAZON JP",
                    "running_balance": "141500",
                    "page_number": 2,
                },
                {
                    "tx_type": "expense",
                    "amount": "4500",
                    "currency": "JPY",
                    "occurred_at": "2026-11-08T00:00:00+09:00",
                    "merchant": "UNIQLO GINZA",
                    "running_balance": "137000",
                    "page_number": 2,
                },
                {
                    "tx_type": "expense",
                    "amount": "7000",
                    "currency": "JPY",
                    "occurred_at": "2026-11-09T00:00:00+09:00",
                    "merchant": "TOKYO GAS",
                    "running_balance": "130000",
                    "page_number": 2,
                },
            ],
        }
    )

    doc_res = await engine.extract(file_bytes=clean_pdf, filename="mufg_2page.pdf")
    assert len(doc_res.batch.items) == 9
    assert doc_res.reconciliation.gate == "green"
    assert doc_res.reconciliation.auto_healed_pages == [2]
    assert doc_res.reconciliation.discrepancy_amount == Decimal("0.0000")
    assert doc_res.privacy_mode == "visual_redacted_zdr"
    assert doc_res.page_provenance[0]["final_route"] == "clean_text"
    assert doc_res.page_provenance[1]["final_route"] == "visual_multimodal"
    assert doc_res.page_provenance[1]["auto_healed"] is True


@pytest.mark.asyncio
async def test_phase1_truncation_guard_auto_splits_2page_visual_chunk(
    llm_gateway: LLMGateway,
    mock_provider: MockLLMProvider,
) -> None:
    """When a 2-page visual chunk hits finish_reason='length', it auto-splits into 1-page calls."""
    scanned_pdf = _build_scanned_two_page_pdf()
    engine = PdfStatementEngine(llm_gateway, PrivacyGate())

    # 1st call (2-page chunk) returns truncated finish_reason='length'
    mock_provider.enqueue_response(
        {
            "__mock_finish_reason__": "length",
            "is_financial_document": True,
            "items": [
                {
                    "tx_type": "expense",
                    "amount": "1000",
                    "currency": "JPY",
                    "occurred_at": "2026-11-01T00:00:00+09:00",
                    "merchant": "PARTIAL",
                    "running_balance": "99000",
                    "page_number": 1,
                },
            ],
        }
    )
    # Split sub-call 1 (Page 1) & sub-call 2 (Page 2) both finish cleanly
    mock_provider.enqueue_response(
        {
            "is_financial_document": True,
            "items": [
                {
                    "tx_type": "expense",
                    "amount": "1000",
                    "currency": "JPY",
                    "occurred_at": "2026-11-01T00:00:00+09:00",
                    "merchant": "STORE A",
                    "running_balance": "99000",
                    "page_number": 1,
                },
            ],
        }
    )
    mock_provider.enqueue_response(
        {
            "is_financial_document": True,
            "items": [
                {
                    "tx_type": "expense",
                    "amount": "2000",
                    "currency": "JPY",
                    "occurred_at": "2026-11-02T00:00:00+09:00",
                    "merchant": "STORE B",
                    "running_balance": "97000",
                    "page_number": 2,
                },
            ],
        }
    )

    doc_res = await engine.extract(file_bytes=scanned_pdf, filename="scanned_2p.pdf")
    assert len(doc_res.batch.items) == 2
    assert doc_res.reconciliation.gate == "green"
    assert doc_res.reconciliation.discrepancy_amount == Decimal("0.0000")


@pytest.mark.asyncio
async def test_phase1_encrypted_pdf_in_ram_unlock_and_red_gate_on_chat_api(
    api_client: AsyncClient,
    db_manager: DatabaseManager,
    mock_provider: MockLLMProvider,
    two_test_users: tuple[User, User],
) -> None:
    """Chat API prompts for password on encrypted PDF, rejects wrong pass, unlocks in RAM on right
    pass.
    """
    user_a, _ = two_test_users
    headers_a = await _auth_headers(api_client, user_a.id)
    enc_pdf = _encrypt_pdf(_build_two_page_clean_pdf(), "19950815")

    # 1. Without password -> clarify requires_pdf_password=True, password_error=False
    r_no_pass = await api_client.post(
        "/api/v1/agent/attachments/propose",
        headers=headers_a,
        data={"locale": "vi"},
        files=[("files", ("rakuten_locked.pdf", enc_pdf, "application/pdf"))],
    )
    assert r_no_pass.status_code == 200
    b1 = r_no_pass.json()
    assert b1["intent"] == "clarify"
    assert b1["data"]["requires_pdf_password"] is True
    assert b1["data"]["password_error"] is False
    assert b1["action_proposal"] is None

    # 2. Wrong password -> clarify requires_pdf_password=True, password_error=True
    r_bad_pass = await api_client.post(
        "/api/v1/agent/attachments/propose",
        headers=headers_a,
        data={"locale": "vi", "pdf_password": "wrong-password"},
        files=[("files", ("rakuten_locked.pdf", enc_pdf, "application/pdf"))],
    )
    assert r_bad_pass.status_code == 200
    b2 = r_bad_pass.json()
    assert b2["data"]["requires_pdf_password"] is True
    assert b2["data"]["password_error"] is True
    assert b2["action_proposal"] is None

    # 3. Correct password -> unlocks in RAM and returns verified GREEN Statement Import Proposal!
    mock_provider.enqueue_response(
        {
            "is_financial_document": True,
            "items": [
                {
                    "tx_type": "expense",
                    "amount": "1200",
                    "currency": "JPY",
                    "occurred_at": "2026-11-01T00:00:00+09:00",
                    "merchant": "7-ELEVEN SHIBUYA",
                    "running_balance": "98800",
                    "page_number": 1,
                },
                {
                    "tx_type": "expense",
                    "amount": "3800",
                    "currency": "JPY",
                    "occurred_at": "2026-11-02T00:00:00+09:00",
                    "merchant": "UNIQLO",
                    "running_balance": "95000",
                    "page_number": 1,
                },
            ],
        }
    )
    r_ok = await api_client.post(
        "/api/v1/agent/attachments/propose",
        headers=headers_a,
        data={"locale": "vi", "pdf_password": "19950815"},
        files=[("files", ("rakuten_locked.pdf", enc_pdf, "application/pdf"))],
    )
    assert r_ok.status_code == 200
    b3 = r_ok.json()
    assert b3["intent"] == "propose_action"
    assert b3["action_proposal"] is not None
    assert b3["action_proposal"]["preview"]["reconciliation"]["gate"] == "green"
    assert b3["action_proposal"]["preview"]["privacy_mode"] == "local_scrubbed_only"

    # Zero transactions written prior to Confirm
    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        assert len((await ro.execute(select(Transaction))).scalars().all()) == 0
