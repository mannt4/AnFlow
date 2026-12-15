"""Phase 3 Comprehensive Test Suite (ADR-001 Step 2: Clean-Text PDF Fast-Path & SSE).

Verifies:
1. 25-page (500-row) Clean-Text Borderless Tabular PDF Fast-Path via `pdfplumber` X-column
   projection + Python `Decimal` Row Engine:
   - 0 LLM calls (`$0.000000`, `extraction_tier == "template"`), 100% row recall, `< 6s` latency.
   - Exact per-row `page_number` tracking (pages 1..25), sparse Debit/Credit columns, wrapped
     multi-line descriptions, repeated headers stripped, `0.0%` PII leakage, `GREEN` balance check.
2. Cryptic unseen PDF column headers -> 1-shot `CsvSchemaSpec` persisted in PostgreSQL
   `tabular_schema_specs` (0% raw PII in LLM prompt) -> 2nd upload runs at `$0` / 0 LLM calls.
3. Closed-Loop Page-Level Auto-Heal on Clean-Text Tabular Fast-Path: when ONLY Page 2 has a
   corrupted amount/balance cell, Pages 1 & 3 stay on `$0` fast-path and ONLY Page 2 escalates
   to Visual Multimodal -> heals to `GREEN`.
4. `POST /api/v1/agent/attachments/propose/stream` SSE streaming on a 1,000-row statement:
   - Emits monotonic `progress` events (reading -> extracting -> verifying -> resolving -> staging)
     and `final` `AgentChatResponse` with `0` DB writes before Confirm, then commits all 1,000
     rows deterministically with `0.0000` Preview-vs-Confirm drift & `0` LLM calls on Confirm.
5. Upfront HTTP validation (`415` / `422`) and In-RAM AES-256 encrypted PDF unlock over SSE.
"""

from __future__ import annotations

import io
import json
import time
import uuid
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient
from pypdf import PdfReader, PdfWriter
from sqlalchemy import delete, select

from app.core.database import DatabaseManager
from app.db.models import TabularSchemaSpecRecord, Transaction, User
from app.ingestion.pdf_engine import PdfStatementEngine, extract_pdf_table_grid
from app.ingestion.tabular import clear_csv_schema_cache
from app.llm.gateway import LLMGateway
from app.llm.mock_provider import MockLLMProvider
from app.privacy.gate import PrivacyGate


async def _auth_headers(api_client: AsyncClient, user_id: uuid.UUID) -> dict[str, str]:
    resp = await api_client.post("/api/v1/auth/dev-token", json={"user_id": str(user_id)})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _build_tabular_pdf(
    pages_spec: list[list[tuple[float, float, str]]],
) -> bytes:
    """Build a valid multi-page clean-text PDF with exact `(x, y, text)` positioned operators."""
    # Object 1: Catalog, Object 2: Pages, Object 3: Helvetica Font
    # Each page i uses 2 objects: page_obj_id = 4 + 2*i, stream_obj_id = 5 + 2*i
    n_pages = len(pages_spec)
    page_ids = [4 + 2 * i for i in range(n_pages)]
    kids_str = " ".join(f"{pid} 0 R" for pid in page_ids)

    objs: list[bytes] = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        f"2 0 obj\n<< /Type /Pages /Kids [{kids_str}] /Count {n_pages} >>\nendobj\n".encode(
            "latin-1"
        ),
        b"3 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
    ]

    for i, ops in enumerate(pages_spec):
        page_obj_id = 4 + 2 * i
        stream_obj_id = 5 + 2 * i
        lines = [
            f"BT /F1 9 Tf {x:.1f} {y:.1f} Td ({_pdf_escape(txt)}) Tj ET"
            for x, y, txt in ops
        ]
        stream_bytes = "\n".join(lines).encode("latin-1")
        objs.append(
            f"{page_obj_id} 0 obj\n"
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {stream_obj_id} 0 R >>\n"
            f"endobj\n".encode("latin-1")
        )
        objs.append(
            f"{stream_obj_id} 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode(
                "latin-1"
            )
            + stream_bytes
            + b"\nendstream\nendobj\n"
        )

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


def _encrypt_pdf(pdf_bytes: bytes, password: str) -> bytes:
    reader = PdfReader(io.BytesIO(pdf_bytes))
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)
    writer.encrypt(password, algorithm="AES-256")
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _parse_sse_events(raw_text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for block in raw_text.split("\n\n"):
        block = block.strip()
        if not block:
            continue
        data_lines = [
            line[5:].lstrip()
            for line in block.splitlines()
            if line.startswith("data:")
        ]
        if data_lines:
            events.append(json.loads("\n".join(data_lines)))
    return events


def _make_25_page_statement_pdf() -> tuple[bytes, int, Decimal]:
    """Generate a realistic 25-page (500-row) borderless clean-text PDF with sparse Debit/Credit."""
    pages_spec: list[list[tuple[float, float, str]]] = []
    balance = Decimal("2000000")
    cur_day = date(2026, 1, 1)
    total_rows = 0
    total_expense = Decimal("0")

    for p in range(25):
        ops: list[tuple[float, float, str]] = []
        # Top print noise (margin)
        ops.append((40.0, 775.0, f"https://bank.example.jp/stmt?p={p + 1}"))
        if p == 0:
            # Customer PII header on Page 1 (must NEVER leak!)
            ops.append(
                (40.0, 745.0, "Account Holder: NGUYEN VAN SECRET  Account No: 1234567890")
            )
            ops.append((40.0, 728.0, "Currency: JPY  Statement Period: 2026/01 - 2026/12"))

        # Repeated column header on EVERY page!
        hdr_y = 700.0
        ops.append((40.0, hdr_y, "Date"))
        ops.append((130.0, hdr_y, "Description"))
        ops.append((360.0, hdr_y, "Debit"))
        ops.append((435.0, hdr_y, "Credit"))
        ops.append((515.0, hdr_y, "Balance"))

        y = 678.0
        for r in range(20):
            dt_str = cur_day.strftime("%Y/%m/%d")
            if r == 0 and p % 5 == 0:
                # Periodic salary credit (sparse Debit!)
                amt = Decimal("250000")
                balance += amt
                ops.append((40.0, y, dt_str))
                ops.append((130.0, y, f"SALARY ACME CORP M{p // 5 + 1}"))
                ops.append((435.0, y, f"{int(amt):,}"))
                ops.append((515.0, y, f"{int(balance):,}"))
            else:
                # Regular expense debit (sparse Credit!)
                amt = Decimal(500 + ((p * 20 + r) % 9) * 100)
                balance -= amt
                total_expense += amt
                ops.append((40.0, y, dt_str))
                ops.append((130.0, y, f"7-ELEVEN SHIBUYA #{p + 1}-{r + 1}"))
                ops.append((360.0, y, f"{int(amt):,}"))
                ops.append((515.0, y, f"{int(balance):,}"))
                # Add wrapped multi-line continuation on row 1 of Page 1
                if p == 0 and r == 1:
                    y -= 12.0
                    ops.append((130.0, y, "TOKYO STATION BRANCH"))
            total_rows += 1
            y -= 26.0
            if (r + 1) % 3 == 0:
                cur_day += timedelta(days=1)

        # Bottom print footer
        ops.append((40.0, 20.0, f"Page {p + 1} of 25"))
        pages_spec.append(ops)

    return _build_tabular_pdf(pages_spec), total_rows, total_expense


# ---------------------------------------------------------------------------
# 1. 25-Page (500-Row) Clean-Text PDF Fast-Path: $0, 100% Recall, < 6s, 0% PII
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_phase3_25_page_clean_tabular_pdf_fastpath_zero_dollar_and_zero_pii(
    llm_gateway: LLMGateway,
    mock_provider: MockLLMProvider,
) -> None:
    clear_csv_schema_cache()
    pdf_bytes, expected_rows, _ = _make_25_page_statement_pdf()
    assert expected_rows == 500

    engine = PdfStatementEngine(llm_gateway, PrivacyGate())
    calls_before = mock_provider.call_count
    progress_events: list[dict[str, Any]] = []

    async def _collect_progress(evt: dict[str, Any]) -> None:
        progress_events.append(evt)

    t0 = time.perf_counter()
    doc_res = await engine.extract(
        file_bytes=pdf_bytes,
        filename="annual_statement_25p.pdf",
        currency_hint="JPY",
        on_progress=_collect_progress,
    )
    elapsed_s = time.perf_counter() - t0

    # ADR-001 Exit Gate: 20-40 page clean PDF < 6s, < $0.005 (here $0!), 0% PII!
    assert elapsed_s < 6.0
    assert mock_provider.call_count == calls_before  # strictly 0 LLM calls!
    assert doc_res.total_cost_usd == Decimal("0.000000")
    assert doc_res.extraction_tier == "template"
    assert doc_res.privacy_mode == "local_scrubbed_only"
    assert len(doc_res.batch.items) == 500
    assert doc_res.reconciliation.mode == "running_balance_chain"
    assert doc_res.reconciliation.gate == "green"
    assert doc_res.reconciliation.discrepancy_amount == Decimal("0.0000")

    # Verify wrapped multi-line description merged cleanly on Page 1 row 2
    assert "TOKYO STATION BRANCH" in doc_res.batch.items[1].merchant

    # Verify exact page_number provenance across all 25 pages
    pages_seen = {int(it.metadata["page_number"]) for it in doc_res.batch.items}
    assert pages_seen == set(range(1, 26))
    assert all(
        p["final_route"] == "clean_text_tabular_fastpath" for p in doc_res.page_provenance
    )

    # Verify 0% PII leakage in every extracted item
    for it in doc_res.batch.items:
        blob = f"{it.merchant} {it.merchant_normalized} {it.note or ''} {it.metadata}"
        assert "NGUYEN VAN SECRET" not in blob
        assert "1234567890" not in blob

    # Verify progress callbacks fired
    stages = [e["stage"] for e in progress_events]
    assert "probing_pages" in stages
    assert "extracting" in stages
    assert "verifying" in stages


# ---------------------------------------------------------------------------
# 2. Cryptic Unseen PDF Headers -> 1-Shot Schema Persisted in DB Cache ($0 2nd run)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_phase3_cryptic_unseen_pdf_header_1shot_schema_persisted_in_db_cache(
    db_manager: DatabaseManager,
    llm_gateway: LLMGateway,
    mock_provider: MockLLMProvider,
) -> None:
    clear_csv_schema_cache()

    # Clean any stale test spec from previous runs
    async with db_manager.admin_session() as sess:
        await sess.execute(
            delete(TabularSchemaSpecRecord).where(
                TabularSchemaSpecRecord.profile_source == "unseen_cryptic_pdf_v1"
            )
        )
        await sess.commit()

    # Cryptic column names unknown to heuristic regexes + PII banner on Page 1
    tag = uuid.uuid4().hex[:6]
    page_ops: list[tuple[float, float, str]] = [
        (40.0, 750.0, "Customer: secret.user@example.com  Phone: 090-1234-5678"),
        (40.0, 700.0, f"XDt_{tag}"),
        (130.0, 700.0, f"XNar_{tag}"),
        (360.0, 700.0, f"XOut_{tag}"),
        (435.0, 700.0, f"XIn_{tag}"),
        (515.0, 700.0, f"XEnd_{tag}"),
        (40.0, 675.0, "2026/08/01"),
        (130.0, 675.0, "STARBUCKS GINZA"),
        (360.0, 675.0, "650"),
        (515.0, 675.0, "99,350"),
        (40.0, 650.0, "2026/08/02"),
        (130.0, 650.0, "LAWSON SHIBUYA"),
        (360.0, 650.0, "850"),
        (515.0, 650.0, "98,500"),
        (40.0, 625.0, "2026/08/03"),
        (130.0, 625.0, "SALARY ACME"),
        (435.0, 625.0, "200,000"),
        (515.0, 625.0, "298,500"),
    ]
    pdf_bytes = _build_tabular_pdf([page_ops])

    # Confirm grid extraction builds exact 5-column table before calling engine
    grid_rows, grid_pages = extract_pdf_table_grid(pdf_bytes, [0])
    assert len(grid_rows) >= 4
    assert all(p == 1 for p in grid_pages)

    # Intercept LLM prompt via custom handler to assert 0% raw PII in the 1-shot schema call
    captured_prompts: list[list[dict[str, Any]]] = []

    def _capture_and_reply(
        messages: list[dict[str, Any]], _meta: dict[str, Any] | None
    ) -> str | None:
        captured_prompts.append(messages)
        return json.dumps(
            {
                "profile_name": "unseen_cryptic_pdf_v1",
                "date_col": 0,
                "merchant_cols": [1],
                "debit_col": 2,
                "credit_col": 3,
                "balance_col": 4,
                "settlement_currency": "JPY",
                "date_dayfirst": False,
            }
        )

    mock_provider.register_handler(_capture_and_reply)

    engine = PdfStatementEngine(llm_gateway, PrivacyGate())
    calls_before = mock_provider.call_count

    try:
        async with db_manager.admin_session() as sess:
            res1 = await engine.extract(
                file_bytes=pdf_bytes,
                filename="cryptic_bank.pdf",
                currency_hint="JPY",
                db_session=sess,
            )
            await sess.commit()

        assert mock_provider.call_count == calls_before + 1
        assert len(res1.batch.items) == 3
        assert res1.reconciliation.gate == "green"
        assert res1.reconciliation.discrepancy_amount == Decimal("0.0000")
        assert res1.privacy_mode == "local_scrubbed_only"
        assert res1.page_provenance[0]["final_route"] == "clean_text_tabular_fastpath"

        # Verify 0% raw PII in the single 1-shot LLM prompt!
        assert len(captured_prompts) == 1
        last_prompt = json.dumps(captured_prompts[0], ensure_ascii=False)
        assert "secret.user@example.com" not in last_prompt
        assert "090-1234-5678" not in last_prompt

        # Clear in-memory cache -> 2nd upload MUST hit PostgreSQL `tabular_schema_specs` at $0!
        clear_csv_schema_cache()
        calls_before_2 = mock_provider.call_count
        async with db_manager.admin_session() as sess:
            res2 = await engine.extract(
                file_bytes=pdf_bytes,
                filename="cryptic_bank_month2.pdf",
                currency_hint="JPY",
                db_session=sess,
            )
        assert mock_provider.call_count == calls_before_2  # strictly 0 LLM calls!
        assert res2.total_cost_usd == Decimal("0.000000")
        assert res2.extraction_tier == "template"
        assert len(res2.batch.items) == 3
        assert res2.reconciliation.gate == "green"
    finally:
        async with db_manager.admin_session() as sess:
            await sess.execute(
                delete(TabularSchemaSpecRecord).where(
                    TabularSchemaSpecRecord.profile_source == "unseen_cryptic_pdf_v1"
                )
            )
            await sess.commit()


# ---------------------------------------------------------------------------
# 3. Closed-Loop Page-Level Auto-Heal on Clean-Text Tabular Fast-Path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_phase3_clean_tabular_fastpath_closed_loop_page_auto_heal(
    llm_gateway: LLMGateway,
    mock_provider: MockLLMProvider,
) -> None:
    clear_csv_schema_cache()

    def _hdr() -> list[tuple[float, float, str]]:
        return [
            (40.0, 700.0, "Date"),
            (130.0, 700.0, "Description"),
            (360.0, 700.0, "Debit"),
            (435.0, 700.0, "Credit"),
            (515.0, 700.0, "Balance"),
        ]

    # Page 1: clean (100,000 -> 99,000 -> 97,000)
    p1 = _hdr() + [
        (40.0, 675.0, "2026/09/01"),
        (130.0, 675.0, "7-ELEVEN"),
        (360.0, 675.0, "1,000"),
        (515.0, 675.0, "99,000"),
        (40.0, 650.0, "2026/09/02"),
        (130.0, 650.0, "LAWSON"),
        (360.0, 650.0, "2,000"),
        (515.0, 650.0, "97,000"),
    ]
    # Page 2: corrupted debit text ("500" instead of "5,000") -> balance jumps 97,000 -> 92,000!
    p2 = _hdr() + [
        (40.0, 675.0, "2026/09/03"),
        (130.0, 675.0, "UNIQLO GINZA"),
        (360.0, 675.0, "500"),
        (515.0, 675.0, "92,000"),
    ]
    # Page 3: clean (92,000 -> 90,500)
    p3 = _hdr() + [
        (40.0, 675.0, "2026/09/04"),
        (130.0, 675.0, "STARBUCKS"),
        (360.0, 675.0, "1,500"),
        (515.0, 675.0, "90,500"),
    ]
    pdf_bytes = _build_tabular_pdf([p1, p2, p3])

    # Auto-heal escalates ONLY Page 2 to Visual Multimodal -> returns exact 5,000 JPY!
    mock_provider.enqueue_response(
        {
            "is_financial_document": True,
            "items": [
                {
                    "tx_type": "expense",
                    "amount": "5000",
                    "currency": "JPY",
                    "occurred_at": "2026-09-03T00:00:00+09:00",
                    "merchant": "UNIQLO GINZA",
                    "running_balance": "92000",
                    "page_number": 2,
                }
            ],
        }
    )

    engine = PdfStatementEngine(llm_gateway, PrivacyGate())
    calls_before = mock_provider.call_count
    res = await engine.extract(file_bytes=pdf_bytes, filename="heal_3p.pdf", currency_hint="JPY")

    # Only 1 Visual LLM call (strictly for suspect Page 2!), Pages 1 & 3 stay on $0 fast-path!
    assert mock_provider.call_count == calls_before + 1
    assert len(res.batch.items) == 4
    assert res.reconciliation.gate == "green"
    assert res.reconciliation.auto_healed_pages == [2]
    assert res.reconciliation.discrepancy_amount == Decimal("0.0000")
    assert res.page_provenance[0]["final_route"] == "clean_text_tabular_fastpath"
    assert res.page_provenance[1]["final_route"] == "visual_multimodal"
    assert res.page_provenance[1]["auto_healed"] is True
    assert res.page_provenance[2]["final_route"] == "clean_text_tabular_fastpath"


# ---------------------------------------------------------------------------
# 4. SSE `/attachments/propose/stream` on 1,000-Row Statement + 0-Drift Confirm
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_phase3_sse_propose_stream_1000_row_statement_and_confirm(
    api_client: AsyncClient,
    db_manager: DatabaseManager,
    two_test_users: tuple[User, User],
    mock_provider: MockLLMProvider,
) -> None:
    user_a, _ = two_test_users
    headers_a = await _auth_headers(api_client, user_a.id)

    # Generate 1,000-row annual bank CSV with exact running balances
    lines = ["日付,摘要,支払い金額,預かり金額,差引残高"]
    balance = Decimal("5000000")
    cur_day = date(2026, 1, 1)
    expected_expense_count = 0
    expected_expense_total = Decimal("0")

    for i in range(1000):
        dt_str = cur_day.strftime("%Y/%m/%d")
        if i % 100 == 0:
            amt = Decimal("300000")
            balance += amt
            lines.append(f"{dt_str},給与 株式会社テック,,{amt},{balance}")
        elif i % 50 == 25:
            amt = Decimal("40000")
            balance -= amt
            lines.append(f"{dt_str},口座振替 楽天カード,{amt},,{balance}")
        else:
            amt = Decimal(600 + (i % 7) * 100)
            balance -= amt
            expected_expense_count += 1
            expected_expense_total += amt
            lines.append(f"{dt_str},セブン－イレブン 渋谷,{amt},,{balance}")
        if (i + 1) % 3 == 0:
            cur_day += timedelta(days=1)

    csv_1000 = ("\n".join(lines) + "\n").encode()

    resp = await api_client.post(
        "/api/v1/agent/attachments/propose/stream",
        headers=headers_a,
        data={"locale": "vi", "as_of_date": "2026-12-01"},
        files=[("files", ("annual_1000.csv", csv_1000, "text/csv"))],
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")

    events = _parse_sse_events(resp.text)
    progress_evts = [e for e in events if e.get("event") == "progress"]
    final_evts = [e for e in events if e.get("event") == "final"]
    assert len(progress_evts) >= 4
    assert len(final_evts) == 1

    # Verify monotonic progress percentages & calm stages
    pcts = [int(e["percent"]) for e in progress_evts]
    assert pcts == sorted(pcts)
    stages = {e["stage"] for e in progress_evts}
    assert {"reading", "extracting", "verifying", "resolving", "staging"} <= stages

    chat_resp = final_evts[0]["response"]
    proposal = chat_resp["action_proposal"]
    assert proposal is not None
    assert proposal["action_type"] == "import_statement"
    preview = proposal["preview"]
    assert preview["reconciliation"]["gate"] == "green"
    assert preview["true_expense_count"] == expected_expense_count
    assert Decimal(preview["true_expense_total_base"]) == expected_expense_total
    assert preview["filtered_transfers_count"] == 20  # 20 Rakuten Card repayments filtered

    # Propose-then-Confirm invariant: 0 rows written before Confirm!
    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        assert len((await ro.execute(select(Transaction))).scalars().all()) == 0

    # Confirm all 1,000 rows deterministically -> 0 LLM calls, 0.0000 drift!
    calls_before_confirm = mock_provider.call_count
    conf = await api_client.post(
        f"/api/v1/agent/actions/{proposal['id']}/confirm",
        headers=headers_a,
    )
    assert conf.status_code == 200
    assert mock_provider.call_count == calls_before_confirm
    exec_res = conf.json()["executed_result"]
    assert exec_res["imported_transactions_count"] == 1000
    assert Decimal(exec_res["committed_true_expense_total_base"]) == expected_expense_total

    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        assert len((await ro.execute(select(Transaction))).scalars().all()) == 1000


# ---------------------------------------------------------------------------
# 5. SSE Upfront HTTP Validation & In-RAM Encrypted PDF Unlock
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_phase3_sse_upfront_validation_and_encrypted_tabular_pdf_unlock(
    api_client: AsyncClient,
    two_test_users: tuple[User, User],
    mock_provider: MockLLMProvider,
) -> None:
    user_a, _ = two_test_users
    headers_a = await _auth_headers(api_client, user_a.id)

    # Unsupported media type -> upfront HTTP 415 (before streaming)
    r415 = await api_client.post(
        "/api/v1/agent/attachments/propose/stream",
        headers=headers_a,
        files=[("files", ("malware.exe", b"MZ\x90\x00", "application/octet-stream"))],
    )
    assert r415.status_code == 415

    # Corrupted fake xlsx -> upfront HTTP 422 (before streaming)
    r422 = await api_client.post(
        "/api/v1/agent/attachments/propose/stream",
        headers=headers_a,
        files=[
            (
                "files",
                (
                    "broken.xlsx",
                    b"PK\x03\x04corrupted",
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                ),
            )
        ],
    )
    assert r422.status_code == 422

    # AES-256 encrypted clean tabular PDF -> password prompt -> unlock in RAM at $0 over SSE!
    plain_pdf = _build_tabular_pdf(
        [
            [
                (40.0, 700.0, "Date"),
                (130.0, 700.0, "Description"),
                (360.0, 700.0, "Debit"),
                (435.0, 700.0, "Credit"),
                (515.0, 700.0, "Balance"),
                (40.0, 675.0, "2026/10/01"),
                (130.0, 675.0, "7-ELEVEN SHIBUYA"),
                (360.0, 675.0, "1,200"),
                (515.0, 675.0, "98,800"),
                (40.0, 650.0, "2026/10/02"),
                (130.0, 650.0, "LAWSON TOKYO"),
                (360.0, 650.0, "800"),
                (515.0, 650.0, "98,000"),
            ]
        ]
    )
    enc_pdf = _encrypt_pdf(plain_pdf, "pass2026")

    r_locked = await api_client.post(
        "/api/v1/agent/attachments/propose/stream",
        headers=headers_a,
        data={"locale": "vi"},
        files=[("files", ("locked_table.pdf", enc_pdf, "application/pdf"))],
    )
    assert r_locked.status_code == 200
    ev_locked = _parse_sse_events(r_locked.text)
    final_locked = next(e["response"] for e in ev_locked if e.get("event") == "final")
    assert final_locked["data"]["requires_pdf_password"] is True
    assert final_locked["action_proposal"] is None

    # Unlock in RAM with correct password -> $0 fast-path + GREEN reconciliation over SSE!
    calls_before = mock_provider.call_count
    r_ok = await api_client.post(
        "/api/v1/agent/attachments/propose/stream",
        headers=headers_a,
        data={"locale": "vi", "pdf_password": "pass2026"},
        files=[("files", ("locked_table.pdf", enc_pdf, "application/pdf"))],
    )
    assert r_ok.status_code == 200
    assert mock_provider.call_count == calls_before
    ev_ok = _parse_sse_events(r_ok.text)
    final_ok = next(e["response"] for e in ev_ok if e.get("event") == "final")
    prop = final_ok["action_proposal"]
    assert prop is not None
    assert prop["preview"]["reconciliation"]["gate"] == "green"
    assert prop["preview"]["privacy_mode"] == "local_scrubbed_only"
    assert Decimal(prop["preview"]["true_expense_total_base"]) == Decimal("2000.0000")
