"""Contract & E2E API tests for Multimodal Extraction, Statement Import, and HMAC Webhooks."""

from __future__ import annotations

import io
import json
import time
import uuid
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.security import compute_webhook_signature
from app.db.models import IngestJob, Transaction, User
from app.llm import MockLLMProvider


@pytest.mark.asyncio
async def test_health_endpoint(api_client: AsyncClient) -> None:
    resp = await api_client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


@pytest.mark.asyncio
async def test_multimodal_quick_text_multi_currency_code_switched_split(
    api_client: AsyncClient,
    two_test_users: tuple[User, User],
) -> None:
    """Multi-currency split contract: 'trưa ăn ramen 1100 yên, chuyển mẹ 5 triệu' -> JPY + VND."""
    user_a, _ = two_test_users
    resp = await api_client.post(
        "/api/v1/ingest/multimodal",
        data={
            "channel": "quick_text",
            "user_id": str(user_a.id),
            "text": "trưa ăn ramen 1100 yên, chuyển mẹ 5 triệu",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["action"] == "ingested"
    assert body["transactions_created"] == 2
    txs = body["transactions"]
    currencies = {t["currency_original"]: Decimal(t["amount_original"]) for t in txs}
    assert currencies == {
        "JPY": Decimal("1100.0000"),
        "VND": Decimal("5000000.0000"),
    }


@pytest.mark.asyncio
async def test_multimodal_blocks_batch_screenshot_and_multi_file_uploads(
    api_client: AsyncClient,
    two_test_users: tuple[User, User],
) -> None:
    """Out-of-scope batch_screenshot and multi-file uploads MUST return HTTP 422."""
    user_a, _ = two_test_users
    fake_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32

    # 1. batch_screenshot -> HTTP 422 guiding user to CSV/PDF statement export
    resp = await api_client.post(
        "/api/v1/ingest/multimodal",
        data={
            "channel": "batch_screenshot",
            "user_id": str(user_a.id),
            "source_hint": "paypay",
        },
        files={"file": ("paypay_history.png", fake_png, "image/png")},
    )
    assert resp.status_code == 422
    detail_low = resp.json()["detail"].lower()
    assert "csv" in detail_low and "pdf" in detail_low

    # 2. Multi-file upload on receipt_photo -> HTTP 422 (strictly 1 image = 1 transaction)
    resp_multi = await api_client.post(
        "/api/v1/ingest/multimodal",
        data={"channel": "receipt_photo", "user_id": str(user_a.id)},
        files=[
            ("files", ("r1.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 16, "image/jpeg")),
            ("files", ("r2.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 16, "image/jpeg")),
        ],
    )
    assert resp_multi.status_code == 422


def _load_statement_fixture_bytes(filename: str) -> bytes:
    from pathlib import Path

    stmt_dir = (
        Path(__file__).resolve().parents[2]
        / "evals"
        / "datasets"
        / "real_anonymized"
        / "statements"
    )
    return (stmt_dir / filename).read_bytes()


@pytest.mark.asyncio
async def test_statement_supports_valid_excel_and_rejects_corrupted_excel_with_422(
    api_client: AsyncClient,
    two_test_users: tuple[User, User],
) -> None:
    """Valid `.xlsx`/HTML-`.xls` statements import cleanly; corrupted Excel payloads return 422."""
    user_a, _ = two_test_users

    # Corrupted fake Excel bytes -> HTTP 422
    r_bad = await api_client.post(
        "/api/v1/ingest/statement",
        data={"user_id": str(user_a.id)},
        files={
            "file": (
                "mufg_2026.xlsx",
                b"PK\x03\x04fake-xlsx-payload",
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert r_bad.status_code == 422

    # Valid `.xlsx` & HTML-`.xls` statements -> HTTP 200 with exact rows extracted
    r_xlsx = await api_client.post(
        "/api/v1/ingest/statement",
        data={"user_id": str(user_a.id)},
        files={
            "file": (
                "vn_bank_preamble_footer.xlsx",
                _load_statement_fixture_bytes("vn_bank_preamble_footer.xlsx"),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert r_xlsx.status_code == 200, r_xlsx.text
    assert r_xlsx.json()["transactions_created"] == 3

    r_xls = await api_client.post(
        "/api/v1/ingest/statement",
        data={"user_id": str(user_a.id)},
        files={
            "file": (
                "vn_bank_html_export.xls",
                _load_statement_fixture_bytes("vn_bank_html_export.xls"),
                "application/vnd.ms-excel",
            )
        },
    )
    assert r_xls.status_code == 200, r_xls.text
    assert r_xls.json()["transactions_created"] == 2


@pytest.mark.asyncio
async def test_multimodal_voice_and_receipt_photo_endpoints(
    api_client: AsyncClient,
    two_test_users: tuple[User, User],
) -> None:
    """Verify 3s VN/JP/EN voice audio and paper receipt vision contracts."""
    user_a, _ = two_test_users

    # 1. 3s voice audio (multi-currency VN+JP)
    voice_resp = await api_client.post(
        "/api/v1/ingest/multimodal",
        data={
            "channel": "voice",
            "user_id": str(user_a.id),
            "text": "sáng uống cafe 450 yên và nạp Suica 2000 yên",
        },
        files={"file": ("voice_3s.wav", b"RIFF\x00\x00\x00\x00WAVEfmt ", "audio/wav")},
    )
    assert voice_resp.status_code == 200
    v_data = voice_resp.json()
    assert v_data["transactions_created"] == 2
    amounts = sorted(Decimal(t["amount_original"]) for t in v_data["transactions"])
    assert amounts == [Decimal("450.0000"), Decimal("2000.0000")]

    # 2. Paper receipt photo
    receipt_payload = {
        "source_channel": "receipt_photo",
        "is_financial_document": True,
        "items": [
            {
                "tx_type": "expense",
                "amount": "1840",
                "currency": "JPY",
                "occurred_at": "2026-03-15T18:22:00+09:00",
                "merchant": "AEON STYLE SHINAGAWA",
                "category_hint": "groceries",
                "confidence": 0.96,
            }
        ],
    }
    fake_jpg = b"\xff\xd8\xff\xe0ANFLOW_MOCK_JSON:" + json.dumps(receipt_payload).encode("utf-8")
    receipt_resp = await api_client.post(
        "/api/v1/ingest/multimodal",
        data={"channel": "receipt_photo", "user_id": str(user_a.id)},
        files={"file": ("konbini_receipt.jpg", fake_jpg, "image/jpeg")},
    )
    assert receipt_resp.status_code == 200
    r_data = receipt_resp.json()
    assert r_data["transactions_created"] == 1
    assert r_data["transactions"][0]["merchant_raw_sanitized"] == "AEON STYLE SHINAGAWA"
    assert Decimal(r_data["transactions"][0]["amount_original"]) == Decimal("1840.0000")


@pytest.mark.asyncio
async def test_statement_csv_idempotent_import_and_pdf_upload(
    api_client: AsyncClient,
    mock_provider: MockLLMProvider,
    two_test_users: tuple[User, User],
) -> None:
    """Verify CSV statement parses deterministically at $0 with idempotency, plus PDF support."""
    user_a, _ = two_test_users
    csv_content = (
        "利用日,利用店名,利用金額,通貨\n"
        "2026/03/01,SEVEN-ELEVEN TOKYO,580,JPY\n"
        "2026/03/02,JR EAST MOBILE SUICA,3000,JPY\n"
        "2026/03/03,STARBUCKS SHIBUYA 090-1234-5678,720,JPY\n"
    ).encode()

    # First upload creates 3 rows at $0 (template/deterministic tier) and scrubs phone PII
    r1 = await api_client.post(
        "/api/v1/ingest/statement",
        data={"user_id": str(user_a.id), "currency_hint": "JPY"},
        files={"file": ("rakuten_202603.csv", csv_content, "text/csv")},
    )
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["transactions_created"] == 3
    assert d1["transactions_skipped_duplicate"] == 0
    assert Decimal(d1["telemetry"]["estimated_cost_usd"]) == Decimal("0.000000")
    assert all("090-1234-5678" not in t["merchant_raw_sanitized"] for t in d1["transactions"])

    # Re-uploading exact same CSV is 100% idempotent!
    r2 = await api_client.post(
        "/api/v1/ingest/statement",
        data={"user_id": str(user_a.id), "currency_hint": "JPY"},
        files={"file": ("rakuten_202603.csv", csv_content, "text/csv")},
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["transactions_created"] == 0
    assert d2["transactions_skipped_duplicate"] == 3

    # Build a minimal valid PDF with real extractable text (standard Type1 Helvetica stream)
    pdf_bytes = _build_minimal_text_pdf(
        "Statement Date: 2026/03/15 Merchant: UNIQLO SHIBUYA Amount: 4,990 JPY"
    )
    pdf_resp = await api_client.post(
        "/api/v1/ingest/statement",
        data={"user_id": str(user_a.id), "currency_hint": "JPY"},
        files={"file": ("smbc_statement.pdf", pdf_bytes, "application/pdf")},
    )
    assert pdf_resp.status_code == 200
    pdf_data = pdf_resp.json()
    assert pdf_data["action"] == "ingested"
    assert pdf_data["transactions_created"] == 1
    assert Decimal(pdf_data["transactions"][0]["amount_original"]) == Decimal("4990.0000")
    assert mock_provider.call_count >= 1


def _build_minimal_text_pdf(line: str) -> bytes:
    """Create a valid 1-page PDF containing extractable ASCII text for pypdf testing."""
    escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 50 700 Td ({escaped}) Tj ET".encode()
    objects = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        (
            b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >> endobj\n"
        ),
        b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
        (
            f"5 0 obj << /Length {len(stream)} >> stream\n".encode()
            + stream
            + b"\nendstream endobj\n"
        ),
    ]
    buf = io.BytesIO()
    buf.write(b"%PDF-1.4\n")
    offsets: list[int] = []
    for obj in objects:
        offsets.append(buf.tell())
        buf.write(obj)
    xref_pos = buf.tell()
    buf.write(f"xref\n0 {len(objects) + 1}\n".encode())
    buf.write(b"0000000000 65535 f \n")
    for off in offsets:
        buf.write(f"{off:010d} 00000 n \n".encode())
    buf.write(
        f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_pos}\n%%EOF\n".encode()
    )
    return buf.getvalue()


@pytest.mark.asyncio
async def test_hmac_email_webhook_security_gmail_verify_otp_and_zero_raw_retention(
    api_client: AsyncClient,
    test_settings: Settings,
    db_manager: DatabaseManager,
    two_test_users: tuple[User, User],
    cleanup_domains: list[str],
) -> None:
    """Verify HMAC auth, replay defense, Gmail verify, OTP drop, and Zero Raw Retention."""
    user_a, _ = two_test_users
    recipient = f"{user_a.ingest_alias_token}@ingest.anflow.app"
    domain = f"bank-{uuid.uuid4().hex[:8]}.vcb.test"
    cleanup_domains.append(domain)

    payload_dict = {
        "recipient": recipient,
        "sender": f"alert@{domain}",
        "subject": "Vietcombank - Thông báo biến động số dư",
        "body_text": (
            "STK: 19036482910012\n"
            "Card: 4532-0151-1283-0366\n"
            "Phone: +84 912 345 678\n"
            "Số tiền giao dịch: -250,000 VND\n"
            "Nội dung: PHO THIN LO DUC\n"
            "Thời gian: 15/03/2026 12:10"
        ),
        "message_id": f"wh-tx-{uuid.uuid4().hex[:8]}",
    }
    raw_bytes = json.dumps(payload_dict).encode("utf-8")
    now_ts = str(int(time.time()))

    # 1. Missing signature -> 401
    resp_no_sig = await api_client.post(
        "/api/v1/ingest/email-webhook",
        content=raw_bytes,
        headers={"Content-Type": "application/json"},
    )
    assert resp_no_sig.status_code == 401

    # 2. Bad signature -> 401
    resp_bad_sig = await api_client.post(
        "/api/v1/ingest/email-webhook",
        content=raw_bytes,
        headers={
            "Content-Type": "application/json",
            "X-AnFlow-Timestamp": now_ts,
            "X-AnFlow-Signature": "sha256=deadbeef",
        },
    )
    assert resp_bad_sig.status_code == 401

    # 3. Expired replay timestamp -> 401
    old_ts = str(int(time.time()) - 900)
    old_sig = compute_webhook_signature(test_settings.webhook_hmac_secret, old_ts, raw_bytes)
    resp_old = await api_client.post(
        "/api/v1/ingest/email-webhook",
        content=raw_bytes,
        headers={
            "Content-Type": "application/json",
            "X-AnFlow-Timestamp": old_ts,
            "X-AnFlow-Signature": old_sig,
        },
    )
    assert resp_old.status_code == 401

    # 4. Valid HMAC-signed financial email -> 200 + PII scrubbed + Zero Raw-Email Retention
    good_sig = compute_webhook_signature(test_settings.webhook_hmac_secret, now_ts, raw_bytes)
    resp_ok = await api_client.post(
        "/api/v1/ingest/email-webhook",
        content=raw_bytes,
        headers={
            "Content-Type": "application/json",
            "X-AnFlow-Timestamp": now_ts,
            "X-AnFlow-Signature": good_sig,
        },
    )
    assert resp_ok.status_code == 200
    ok_body = resp_ok.json()
    assert ok_body["action"] == "ingested"
    assert ok_body["pii_redactions"] >= 3
    assert ok_body["transactions_created"] == 1
    assert Decimal(ok_body["transactions"][0]["amount_original"]) == Decimal("250000.0000")

    # Verify Zero Raw-Email Retention in DB (sensitive raw PII is nowhere in persisted rows)
    async with db_manager.readonly_tenant_session(user_a.id) as ro_session:
        tx_rows = (await ro_session.execute(select(Transaction))).scalars().all()
        assert len(tx_rows) == 1
        dumped_meta = json.dumps(tx_rows[0].metadata_json)
        assert "19036482910012" not in dumped_meta
        assert "4532-0151-1283" not in dumped_meta
        assert "912 345 678" not in dumped_meta
        assert "19036482910012" not in tx_rows[0].merchant_raw_sanitized

    # 5. Gmail forwarding verification email via webhook updates user onboarding state
    verify_payload = json.dumps(
        {
            "recipient": recipient,
            "sender": "Gmail Team <forwarding-noreply@google.com>",
            "subject": "Gmail Forwarding Confirmation",
            "body_text": (
                "Confirmation code: 556677889\n"
                "Confirm link: https://mail-settings.google.com/mail/vf-anflow-verify-123"
            ),
        }
    ).encode("utf-8")
    v_sig = compute_webhook_signature(test_settings.webhook_hmac_secret, now_ts, verify_payload)
    resp_verify = await api_client.post(
        "/api/v1/ingest/email-webhook",
        content=verify_payload,
        headers={
            "Content-Type": "application/json",
            "X-AnFlow-Timestamp": now_ts,
            "X-AnFlow-Signature": v_sig,
        },
    )
    assert resp_verify.status_code == 200
    assert resp_verify.json()["action"] == "gmail_verify"

    async with db_manager.readonly_tenant_session(user_a.id) as ro_session:
        u_row = (await ro_session.execute(select(User))).scalar_one()
        assert u_row.gmail_forward_status == "pending_verification"
        assert u_row.gmail_verify_code == "556677889"
        assert (
            u_row.gmail_verify_url == "https://mail-settings.google.com/mail/vf-anflow-verify-123"
        )
        assert u_row.gmail_verify_expires_at is not None

    # 6. OTP email via mock-email endpoint is dropped immediately
    otp_resp = await api_client.post(
        "/api/v1/ingest/mock-email",
        json={
            "user_id": str(user_a.id),
            "sender": "security@rakuten-card.co.jp",
            "subject": "【楽天カード】ワンタイムパスワードのご案内",
            "body_text": "認証コード：334455",
        },
    )
    assert otp_resp.status_code == 200
    assert otp_resp.json()["action"] == "dropped_otp"
    assert otp_resp.json()["transactions_created"] == 0

    async with db_manager.readonly_tenant_session(user_a.id) as ro_session:
        jobs = (await ro_session.execute(select(IngestJob))).scalars().all()
        tiers = {j.extraction_tier for j in jobs}
        assert {"llm", "gmail_verify", "dropped_otp"}.issubset(tiers)
