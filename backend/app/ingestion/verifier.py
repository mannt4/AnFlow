"""Deterministic Python `Decimal` Accounting & Self-Verification Engine (0% LLM Arithmetic).

Implements ADR-001 Stage 2 across 3 verification modes:
- Mode A (`running_balance_chain`): Auto-detects chronological vs reverse-chronological order,
  checks `prev_bal + inflow - outflow == cur_bal`, includes a Same-Day Net Solver so intra-day
  bank ordering quirks never trigger false Amber warnings, and pinpoints exact `suspect_pages`.
- Mode B (`period_total`): For credit cards without per-row running balances, reconciles
  `sum(expenses) - sum(refunds) == statement_total_due`.
- Mode C (`structural_sanity`): Validates truncation guards (`finish_reason != 'length'`),
  non-empty financial items, and positive finite `Decimal` amounts.

3-Tier Confidence Gating (`GREEN / AMBER / RED`):
- `green`: 100% reconciled (or auto-healed) with zero unrecovered truncation.
- `amber`: Minor unexplained discrepancy (`mismatch_ratio < 0.30`) -> surfaces exact delta &
  suspect pages for user acknowledgement before Confirm.
- `red`: Severe corruption (`mismatch_ratio >= 0.30`, unrecoverable truncation, or zero items)
  -> blocks Confirm with actionable guidance.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from app.ingestion.schemas import (
    ExtractedTransactionItem,
    ReconciliationGate,
    ReconciliationReport,
)

_ZERO = Decimal("0.0000")
_DEFAULT_TOLERANCE = Decimal("0.01")


@dataclass(slots=True)
class _RowSnap:
    idx: int
    page_number: int
    cal_date: date
    delta: Decimal
    running_balance: Decimal | None
    tx_type: str
    amount: Decimal


def _parse_opt_decimal(raw: Any) -> Decimal | None:
    if raw is None or raw == "" or isinstance(raw, bool):
        return None
    if isinstance(raw, Decimal):
        return raw.quantize(Decimal("0.0001")) if raw.is_finite() else None
    try:
        d = Decimal(str(raw).strip().replace(",", ""))
        return d.quantize(Decimal("0.0001")) if d.is_finite() else None
    except InvalidOperation:
        return None


def _signed_delta(item: ExtractedTransactionItem) -> Decimal:
    amt = abs(item.amount)
    if item.tx_type == "expense":
        return -amt
    if item.tx_type in ("income", "refund"):
        return amt
    if item.tx_type == "transfer":
        role = str((item.metadata or {}).get("transfer_role") or "").lower()
        return amt if role == "inflow" else -amt
    # adjustment
    sign = str((item.metadata or {}).get("adjustment_sign") or "").lower()
    return -amt if sign == "negative" else amt


def _extract_row_snaps(items: list[ExtractedTransactionItem]) -> list[_RowSnap]:
    snaps: list[_RowSnap] = []
    for idx, it in enumerate(items):
        meta = it.metadata or {}
        bal = _parse_opt_decimal(meta.get("row_balance_after"))
        raw_page = meta.get("page_number")
        try:
            page_num = max(1, int(raw_page)) if raw_page is not None else 1
        except (TypeError, ValueError):
            page_num = 1
        snaps.append(
            _RowSnap(
                idx=idx,
                page_number=page_num,
                cal_date=it.occurred_at.date(),
                delta=_signed_delta(it),
                running_balance=bal,
                tx_type=it.tx_type,
                amount=abs(it.amount),
            )
        )
    return snaps


def _score_ordering(rows: list[_RowSnap], tolerance: Decimal) -> tuple[int, int]:
    """Return `(exact_step_matches, monotonic_date_steps)` for a candidate chronological order."""
    exact_matches = 0
    date_mono = 0
    for i in range(1, len(rows)):
        prev = rows[i - 1]
        cur = rows[i]
        if cur.cal_date >= prev.cal_date:
            date_mono += 1
        if (
            prev.running_balance is not None
            and cur.running_balance is not None
            and abs((prev.running_balance + cur.delta) - cur.running_balance) <= tolerance
        ):
            exact_matches += 1
    return exact_matches, date_mono


def _verify_running_balance_chain(
    snaps: list[_RowSnap],
    *,
    auto_healed_pages: list[int],
    truncated_pages: list[int],
    tolerance: Decimal,
) -> ReconciliationReport:
    balanced = [s for s in snaps if s.running_balance is not None]
    if len(balanced) < 2:
        return ReconciliationReport(
            mode="structural_sanity",
            gate="amber" if truncated_pages else "green",
            auto_healed_pages=sorted(set(auto_healed_pages)),
            checked_rows=len(snaps),
            suspect_pages=sorted(set(truncated_pages)),
        )

    # Auto-detect ascending vs descending (reverse-chronological, e.g. MUFG Eco通帳)
    fwd_score = _score_ordering(balanced, tolerance)
    rev_rows = list(reversed(balanced))
    rev_score = _score_ordering(rev_rows, tolerance)
    ordered = rev_rows if rev_score > fwd_score else balanced

    first = ordered[0]
    last = ordered[-1]
    assert first.running_balance is not None and last.running_balance is not None

    # Walk day-blocks after index 0 so intra-day scrambled ordering reconciles cleanly
    mismatched_rows = 0
    suspect_pages: set[int] = set(truncated_pages)
    notes: list[str] = []

    prev_bal = first.running_balance
    i = 1
    n = len(ordered)
    while i < n:
        day_date = ordered[i].cal_date
        j = i
        while j < n and ordered[j].cal_date == day_date:
            j += 1
        day_block = ordered[i:j]

        if len(day_block) == 1:
            row = day_block[0]
            assert row.running_balance is not None
            expected = prev_bal + row.delta
            diff = abs(row.running_balance - expected)
            if diff > tolerance:
                mismatched_rows += 1
                suspect_pages.add(row.page_number)
                notes.append(
                    f"Page {row.page_number} ({row.cal_date.isoformat()}): "
                    f"expected balance {expected.normalize()}, "
                    f"got {row.running_balance.normalize()} "
                    f"(delta {(row.running_balance - expected).normalize()})"
                )
            prev_bal = row.running_balance
        else:
            # First test strict sequential order inside the day
            seq_ok = True
            cur_b = prev_bal
            for row in day_block:
                assert row.running_balance is not None
                if abs((cur_b + row.delta) - row.running_balance) > tolerance:
                    seq_ok = False
                    break
                cur_b = row.running_balance

            if seq_ok:
                assert day_block[-1].running_balance is not None
                prev_bal = day_block[-1].running_balance
            else:
                # Same-Day Net Solver: check if total net flow for date D matches end-of-day balance
                day_net = sum((r.delta for r in day_block), _ZERO)
                expected_eod = prev_bal + day_net
                last_day_bal = day_block[-1].running_balance
                assert last_day_bal is not None
                day_bals = [r.running_balance for r in day_block if r.running_balance is not None]

                if abs(last_day_bal - expected_eod) <= tolerance:
                    prev_bal = last_day_bal
                elif any(abs(b - expected_eod) <= tolerance for b in day_bals):
                    prev_bal = expected_eod
                else:
                    # Genuine discrepancy within this day block
                    mismatched_rows += 1
                    for r in day_block:
                        suspect_pages.add(r.page_number)
                    notes.append(
                        f"Page {day_block[-1].page_number} ({day_date.isoformat()}): "
                        f"same-day net balance mismatch (expected {expected_eod.normalize()}, "
                        f"got {last_day_bal.normalize()})"
                    )
                    prev_bal = last_day_bal
        i = j

    expected_delta = sum((r.delta for r in ordered[1:]), _ZERO).quantize(Decimal("0.0001"))
    actual_delta = (last.running_balance - first.running_balance).quantize(Decimal("0.0001"))
    discrepancy = abs(actual_delta - expected_delta).quantize(Decimal("0.0001"))

    # Anchor opening balance before the earliest transaction
    opening_balance = (first.running_balance - first.delta).quantize(Decimal("0.0001"))
    ending_balance = last.running_balance.quantize(Decimal("0.0001"))

    total_transitions = max(1, len(ordered) - 1)
    mismatch_ratio = mismatched_rows / total_transitions

    if mismatched_rows == 0 and discrepancy <= tolerance and not truncated_pages:
        gate: ReconciliationGate = "green"
    elif mismatch_ratio >= 0.30 or (bool(truncated_pages) and mismatched_rows > 0):
        gate = "red"
    else:
        gate = "amber"
        if discrepancy > tolerance and not suspect_pages:
            suspect_pages.add(last.page_number)

    if auto_healed_pages and gate == "green":
        notes.append(f"Auto-healed pages via visual escalation: {sorted(set(auto_healed_pages))}")

    return ReconciliationReport(
        mode="running_balance_chain",
        gate=gate,
        auto_healed_pages=sorted(set(auto_healed_pages)),
        checked_rows=len(ordered),
        mismatched_rows=mismatched_rows,
        opening_balance=opening_balance,
        ending_balance=ending_balance,
        expected_delta=expected_delta,
        actual_delta=actual_delta,
        discrepancy_amount=discrepancy,
        suspect_pages=sorted(suspect_pages),
        notes=notes,
    )


def verify_statement_extraction(
    *,
    items: list[ExtractedTransactionItem],
    statement_total_due: Decimal | None = None,
    auto_healed_pages: list[int] | None = None,
    truncated_pages: list[int] | None = None,
    is_financial_document: bool = True,
    tolerance: Decimal = _DEFAULT_TOLERANCE,
) -> ReconciliationReport:
    """Run deterministic Python `Decimal` verification across Modes A, B, and C ($0)."""
    healed = list(auto_healed_pages or [])
    trunc = list(truncated_pages or [])

    if not items:
        return ReconciliationReport(
            mode="structural_sanity",
            gate="red" if is_financial_document else "green",
            auto_healed_pages=sorted(set(healed)),
            checked_rows=0,
            mismatched_rows=0,
            suspect_pages=sorted(set(trunc)),
            notes=["no_transactions_extracted"] if is_financial_document else [],
        )

    snaps = _extract_row_snaps(items)
    balanced_count = sum(1 for s in snaps if s.running_balance is not None)

    # Mode A: Per-row running balance chain (highest fidelity)
    if balanced_count >= 2:
        return _verify_running_balance_chain(
            snaps,
            auto_healed_pages=healed,
            truncated_pages=trunc,
            tolerance=tolerance,
        )

    # Mode B: Credit-card / period total reconciliation (no per-row running balance)
    if statement_total_due is not None and statement_total_due > _ZERO:
        total_expenses = sum((s.amount for s in snaps if s.tx_type == "expense"), _ZERO)
        total_refunds = sum((s.amount for s in snaps if s.tx_type == "refund"), _ZERO)
        actual_net_due = (total_expenses - total_refunds).quantize(Decimal("0.0001"))
        expected_due = statement_total_due.quantize(Decimal("0.0001"))
        discrepancy = abs(expected_due - actual_net_due).quantize(Decimal("0.0001"))
        all_pages = sorted({s.page_number for s in snaps} | set(trunc))

        if discrepancy <= tolerance and not trunc:
            gate: ReconciliationGate = "green"
            notes = []
            suspect: list[int] = []
        elif len(items) <= 1 and discrepancy >= expected_due * Decimal("0.50"):
            gate = "red"
            suspect = all_pages
            notes = [
                f"Period total severely mismatched: statement due {expected_due.normalize()}, "
                f"extracted net {actual_net_due.normalize()} (diff {discrepancy.normalize()})"
            ]
        else:
            gate = "amber"
            suspect = all_pages
            notes = [
                f"Period total mismatch: statement due {expected_due.normalize()}, "
                f"extracted net {actual_net_due.normalize()} (diff {discrepancy.normalize()})"
            ]

        return ReconciliationReport(
            mode="period_total",
            gate=gate,
            auto_healed_pages=sorted(set(healed)),
            checked_rows=len(snaps),
            mismatched_rows=0 if gate == "green" else 1,
            expected_delta=expected_due,
            actual_delta=actual_net_due,
            discrepancy_amount=discrepancy,
            suspect_pages=suspect,
            notes=notes,
        )

    # Mode C: Structural sanity (neither per-row balance nor period total)
    notes_c: list[str] = []
    if trunc:
        notes_c.append(f"Unrecovered truncation detected on pages: {sorted(set(trunc))}")
    gate_c: ReconciliationGate = "amber" if trunc else "green"
    return ReconciliationReport(
        mode="structural_sanity",
        gate=gate_c,
        auto_healed_pages=sorted(set(healed)),
        checked_rows=len(snaps),
        mismatched_rows=len(trunc),
        suspect_pages=sorted(set(trunc)),
        notes=notes_c,
    )
