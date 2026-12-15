"""Phase 4 Hardening, Sandbox Audit Telemetry & CI Release Gate Tests (ADR-001).

Verifies:
1. Statement proposal previews expose strictly PII-free `audit_telemetry` (extraction/resolution
   costs, stage latencies, `privacy_mode`, `resolution_mode`, Tier-0 vs LLM split) for the
   Sandbox Engineering Audit Drawer.
2. All 7 ADR-001 Hard CI Release Gates pass programmatically via `evals.unseen_bank_eval.run_suite`.
"""

from __future__ import annotations

import json
import sys
import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from httpx import AsyncClient

from app.db.models import User

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


async def _auth_headers(api_client: AsyncClient, user_id: uuid.UUID) -> dict[str, str]:
    resp = await api_client.post("/api/v1/auth/dev-token", json={"user_id": str(user_id)})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


@pytest.mark.asyncio
async def test_phase4_statement_proposal_exposes_pii_free_audit_telemetry(
    api_client: AsyncClient,
    two_test_users: tuple[User, User],
) -> None:
    user_a, _ = two_test_users
    headers_a = await _auth_headers(api_client, user_a.id)

    csv_with_pii_preamble = (
        "Account Holder: NGUYEN VAN SECRET,Account No: 1234567890\n"
        "日付,摘要,支払い金額,預かり金額,差引残高\n"
        "2026/07/01,セブン－イレブン 渋谷,680,,99320\n"
        "2026/07/02,口座振替 アプラス,45000,,54320\n"
    ).encode()

    resp = await api_client.post(
        "/api/v1/agent/attachments/propose",
        headers=headers_a,
        data={"locale": "vi", "as_of_date": "2026-07-10"},
        files=[("files", ("mufg_audit.csv", csv_with_pii_preamble, "text/csv"))],
    )
    assert resp.status_code == 200
    proposal = resp.json()["action_proposal"]
    assert proposal is not None
    preview = proposal["preview"]

    tel = preview.get("audit_telemetry")
    assert isinstance(tel, dict)
    assert tel["extraction_tier"] == "template"
    assert tel["privacy_mode"] == "local_scrubbed_only"
    assert tel["resolution_mode"] == "hybrid"
    assert tel["tier0_resolved_count"] >= 1
    assert tel["llm_resolved_count"] >= 1
    assert Decimal(tel["total_cost_usd"]) >= Decimal("0.000000")
    assert isinstance(tel["latency_breakdown_ms"], dict)
    assert "end_to_end_ms" in tel["latency_breakdown_ms"]
    assert "staging_and_resolution_ms" in tel["latency_breakdown_ms"]

    # Zero raw PII anywhere in proposal preview or telemetry
    preview_dump = json.dumps(preview, ensure_ascii=False)
    assert "NGUYEN VAN SECRET" not in preview_dump
    assert "1234567890" not in preview_dump


@pytest.mark.asyncio
async def test_phase4_unseen_bank_ci_eval_gates_all_pass(tmp_path: Path) -> None:
    from evals.unseen_bank_eval import run_suite

    report_file = tmp_path / "unseen_eval_ci.md"
    all_passed, gates = await run_suite(mode="offline", report_path=report_file)
    assert all_passed is True, f"Failed CI gates: {[g for g in gates if not g.passed]}"
    assert len(gates) == 7
    assert report_file.exists()
    content = report_file.read_text(encoding="utf-8")
    assert "**PASS**" in content
    assert "Silent Corruption Escape Rate" in content
    assert "Preview-vs-Confirm Drift" in content
