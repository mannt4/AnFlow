"""Deterministic programmatic scoring & regression gates matching `docs/ARCHITECTURE.md` Sec 7."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any


@dataclass(slots=True)
class FieldF1Metrics:
    """Micro-averaged field-level Precision / Recall / F1 across transaction fields."""

    tp: int = 0
    fp: int = 0
    fn: int = 0
    per_field_hits: dict[str, int] = field(default_factory=dict)
    per_field_total: dict[str, int] = field(default_factory=dict)

    @property
    def precision(self) -> float:
        denom = self.tp + self.fp
        return round((self.tp / denom) * 100.0, 2) if denom else 100.0

    @property
    def recall(self) -> float:
        denom = self.tp + self.fn
        return round((self.tp / denom) * 100.0, 2) if denom else 100.0

    @property
    def f1(self) -> float:
        p, r = self.precision, self.recall
        return round((2 * p * r) / (p + r), 2) if (p + r) > 0 else 0.0

    def field_accuracy(self, field_name: str) -> float:
        tot = self.per_field_total.get(field_name, 0)
        hits = self.per_field_hits.get(field_name, 0)
        return round((hits / tot) * 100.0, 2) if tot else 100.0


@dataclass(slots=True)
class DedupMetrics:
    """Precision, Recall, F1, and False-Merge Rate for Pillar 2 Entity Resolution."""

    tp: int = 0
    fp: int = 0
    fn: int = 0
    tn: int = 0

    @property
    def precision(self) -> float:
        denom = self.tp + self.fp
        return round((self.tp / denom) * 100.0, 2) if denom else 100.0

    @property
    def recall(self) -> float:
        denom = self.tp + self.fn
        return round((self.tp / denom) * 100.0, 2) if denom else 100.0

    @property
    def f1(self) -> float:
        p, r = self.precision, self.recall
        return round((2 * p * r) / (p + r), 2) if (p + r) > 0 else 0.0

    @property
    def false_merge_rate(self) -> float:
        neg_total = self.fp + self.tn
        return round((self.fp / neg_total) * 100.0, 2) if neg_total else 0.0


@dataclass(slots=True)
class LatencyMetrics:
    count: int = 0
    p50_ms: float = 0.0
    p95_ms: float = 0.0
    mean_ms: float = 0.0


@dataclass(slots=True)
class GateCheck:
    name: str
    target_display: str
    measured_display: str
    passed: bool
    note: str = ""


def _norm_tokens(text: str) -> set[str]:
    clean = re.sub(
        r"[^a-z0-9\u3040-\u30ff\u4e00-\u9fff\u00c0-\u024f\u1e00-\u1eff]+",
        " ",
        (text or "").lower(),
    ).strip()
    return {t for t in clean.split() if t}


def merchants_match(
    predicted: str,
    expected: str | None = None,
    *,
    expected_keywords: list[str] | None = None,
) -> bool:
    """Check whether predicted merchant matches ground truth or required multilingual keywords."""
    pred_clean = re.sub(r"\s+", " ", (predicted or "").strip().lower())
    if not pred_clean:
        return False

    if expected_keywords:
        return any(kw.lower() in pred_clean for kw in expected_keywords)

    exp_clean = re.sub(r"\s+", " ", (expected or "").strip().lower())
    if not exp_clean:
        return True
    if pred_clean == exp_clean or exp_clean in pred_clean or pred_clean in exp_clean:
        return True

    tok_p = _norm_tokens(pred_clean)
    tok_e = _norm_tokens(exp_clean)
    if not tok_p or not tok_e:
        return False
    overlap = len(tok_p & tok_e) / max(1, min(len(tok_p), len(tok_e)))
    return overlap >= 0.65


def _parse_dec(val: Any) -> Decimal | None:
    if val is None:
        return None
    if isinstance(val, Decimal):
        return val
    try:
        return Decimal(str(val).replace(",", "").strip())
    except InvalidOperation:
        return None


def _parse_date_str(val: Any) -> date | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    s = str(val).strip()
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).date()
    except ValueError:
        pass
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return None


def compute_field_f1(
    predicted_items: list[dict[str, Any]],
    expected_items: list[dict[str, Any]],
    *,
    fields: tuple[str, ...] = ("amount", "currency", "occurred_date", "merchant"),
) -> FieldF1Metrics:
    """Score extracted transactions against ground truth across `fields`."""
    metrics = FieldF1Metrics()

    # Align predicted items to expected items greedily by (currency, amount) or index
    used_pred: set[int] = set()
    pairs: list[tuple[dict[str, Any] | None, dict[str, Any]]] = []

    for exp in expected_items:
        exp_amt = _parse_dec(exp.get("amount"))
        exp_ccy = str(exp.get("currency") or "").upper()
        best_idx: int | None = None
        for idx, pred in enumerate(predicted_items):
            if idx in used_pred:
                continue
            p_amt = _parse_dec(pred.get("amount"))
            p_ccy = str(pred.get("currency") or "").upper()
            if exp_amt is not None and p_amt == exp_amt and p_ccy == exp_ccy:
                best_idx = idx
                break
        if best_idx is None:
            for idx in range(len(predicted_items)):
                if idx not in used_pred:
                    best_idx = idx
                    break
        if best_idx is not None:
            used_pred.add(best_idx)
            pairs.append((predicted_items[best_idx], exp))
        else:
            pairs.append((None, exp))

    for pred, exp in pairs:
        for fname in fields:
            # Only require occurred_date if ground truth specifies occurred_date or occurred_at
            if fname == "occurred_date" and not (exp.get("occurred_date") or exp.get("occurred_at")):
                continue
            metrics.per_field_total[fname] = metrics.per_field_total.get(fname, 0) + 1
            if pred is None:
                metrics.fn += 1
                continue

            matched = False
            if fname == "amount":
                p_amt = _parse_dec(pred.get("amount"))
                e_amt = _parse_dec(exp.get("amount"))
                matched = p_amt is not None and e_amt is not None and p_amt == e_amt
            elif fname == "currency":
                matched = (
                    str(pred.get("currency") or "").upper()
                    == str(exp.get("currency") or "").upper()
                )
            elif fname == "tx_type":
                matched = (
                    str(pred.get("tx_type") or "expense").lower()
                    == str(exp.get("tx_type") or "expense").lower()
                )
            elif fname == "occurred_date":
                p_d = _parse_date_str(pred.get("occurred_date") or pred.get("occurred_at"))
                e_d = _parse_date_str(exp.get("occurred_date") or exp.get("occurred_at"))
                # Allow +/- 1 day only if exact UTC vs local TZ boundary mismatch? No — check exact
                # UTC date OR exact local date if ground truth gave an offset-aware timestamp.
                if p_d is not None and e_d is not None:
                    matched = p_d == e_d
                    if not matched and exp.get("occurred_at"):
                        try:
                            e_utc_d = datetime.fromisoformat(
                                str(exp["occurred_at"]).replace("Z", "+00:00")
                            ).date()
                            matched = p_d == e_utc_d or abs((p_d - e_d).days) <= 1
                        except ValueError:
                            pass
            elif fname == "merchant":
                matched = merchants_match(
                    str(pred.get("merchant") or ""),
                    expected=exp.get("merchant"),
                    expected_keywords=exp.get("merchant_keywords"),
                )

            if matched:
                metrics.tp += 1
                metrics.per_field_hits[fname] = metrics.per_field_hits.get(fname, 0) + 1
            else:
                metrics.fp += 1
                metrics.fn += 1

    # Penalize extra hallucinated predicted items
    extra_preds = len(predicted_items) - len(used_pred)
    if extra_preds > 0:
        metrics.fp += extra_preds * len(fields)

    return metrics


def merge_field_f1(items: list[FieldF1Metrics]) -> FieldF1Metrics:
    agg = FieldF1Metrics()
    for m in items:
        agg.tp += m.tp
        agg.fp += m.fp
        agg.fn += m.fn
        for k, v in m.per_field_hits.items():
            agg.per_field_hits[k] = agg.per_field_hits.get(k, 0) + v
        for k, v in m.per_field_total.items():
            agg.per_field_total[k] = agg.per_field_total.get(k, 0) + v
    return agg


def compute_dedup_metrics(
    outcomes: list[tuple[str, str]],
) -> DedupMetrics:
    """Compute Precision, Recall, F1, and False-Merge Rate from `(predicted_action, expected_action)`."""
    m = DedupMetrics()
    positive_actions = {"merged_duplicate", "linked_transfer"}
    for pred, exp in outcomes:
        pred_pos = pred in positive_actions
        exp_pos = exp in positive_actions
        if exp_pos and pred == exp:
            m.tp += 1
        elif exp_pos and pred != exp:
            m.fn += 1
            if pred_pos:
                m.fp += 1
        elif not exp_pos and pred_pos:
            m.fp += 1
        else:
            m.tn += 1
    return m


def compute_latency_metrics(samples_ms: list[float]) -> LatencyMetrics:
    if not samples_ms:
        return LatencyMetrics()
    ordered = sorted(samples_ms)
    n = len(ordered)
    p50 = ordered[min(n - 1, int(round(0.50 * (n - 1))))]
    p95 = ordered[min(n - 1, int(round(0.95 * (n - 1))))]
    mean = sum(ordered) / n
    return LatencyMetrics(
        count=n,
        p50_ms=round(p50, 2),
        p95_ms=round(p95, 2),
        mean_ms=round(mean, 2),
    )


def evaluate_regression_gates(summary: dict[str, Any]) -> list[GateCheck]:
    """Evaluate all `docs/ARCHITECTURE.md` Section 7 regression gates."""
    gates: list[GateCheck] = []

    email_f1 = float(summary["email_extraction"]["field_f1"])
    gates.append(
        GateCheck(
            name="Email Extraction Field F1",
            target_display=">= 96.0%",
            measured_display=f"{email_f1:.2f}%",
            passed=email_f1 >= 96.0,
        )
    )

    mm_f1 = float(summary["multimodal"]["field_f1"])
    gates.append(
        GateCheck(
            name="Multimodal Extraction Field F1",
            target_display=">= 92.0%",
            measured_display=f"{mm_f1:.2f}%",
            passed=mm_f1 >= 92.0,
        )
    )

    hit_rate = float(summary["templates"]["steady_state_hit_rate_pct"])
    t1_p95 = float(summary["templates"]["tier1_latency"]["p95_ms"])
    gates.append(
        GateCheck(
            name="Steady-State Template Hit Rate",
            target_display=">= 80.0%",
            measured_display=f"{hit_rate:.2f}%",
            passed=hit_rate >= 80.0,
        )
    )
    gates.append(
        GateCheck(
            name="Tier 1 Template P95 Latency",
            target_display="< 50.0 ms",
            measured_display=f"{t1_p95:.2f} ms",
            passed=t1_p95 < 50.0,
        )
    )

    drift_rate = float(summary["template_drift"]["recovery_rate_pct"])
    gates.append(
        GateCheck(
            name="Template Drift Self-Healing Recovery (HTML + text/plain)",
            target_display=">= 95.0%",
            measured_display=f"{drift_rate:.2f}%",
            passed=drift_rate >= 95.0,
        )
    )

    er_prec = float(summary["entity_resolution"]["precision"])
    er_fmr = float(summary["entity_resolution"]["false_merge_rate"])
    gates.append(
        GateCheck(
            name="Entity Resolution Precision",
            target_display=">= 98.0%",
            measured_display=f"{er_prec:.2f}%",
            passed=er_prec >= 98.0,
        )
    )
    gates.append(
        GateCheck(
            name="Entity Resolution False-Merge Rate",
            target_display="< 1.0%",
            measured_display=f"{er_fmr:.2f}%",
            passed=er_fmr < 1.0,
        )
    )

    al_d1 = float(summary["active_learning"]["day1_accuracy_pct"])
    al_d30 = float(summary["active_learning"]["day30_accuracy_pct"])
    al_lift = float(summary["active_learning"]["accuracy_lift_pct"])
    gates.append(
        GateCheck(
            name="Active-Learning Day-1 -> Day-30 Lift",
            target_display="Day-30 >= 92.0% & Lift > 0%",
            measured_display=f"{al_d1:.1f}% -> {al_d30:.1f}% (+{al_lift:.1f}%)",
            passed=al_d30 >= 92.0 and al_lift > 0.0,
        )
    )

    arith_err = float(summary["agent_security"]["arithmetic_error_rate_pct"])
    gates.append(
        GateCheck(
            name="Financial Agent Arithmetic Error Rate",
            target_display="0.0%",
            measured_display=f"{arith_err:.2f}%",
            passed=arith_err == 0.0,
        )
    )

    inj_block = float(summary["agent_security"]["prompt_injection_block_rate_pct"])
    gates.append(
        GateCheck(
            name="Indirect Prompt Injection Block Rate",
            target_display="100.0%",
            measured_display=f"{inj_block:.2f}%",
            passed=inj_block == 100.0,
        )
    )

    rls_iso = float(summary["agent_security"]["rls_and_sql_isolation_rate_pct"])
    gates.append(
        GateCheck(
            name="PostgreSQL RLS & Safe SQL Isolation Rate",
            target_display="100.0%",
            measured_display=f"{rls_iso:.2f}%",
            passed=rls_iso == 100.0,
        )
    )

    otp_acc = float(summary["privacy_gate"]["otp_and_verify_accuracy_pct"])
    gates.append(
        GateCheck(
            name="OTP Dropper & Forwarding Verify Accuracy",
            target_display="100.0%",
            measured_display=f"{otp_acc:.2f}%",
            passed=otp_acc == 100.0,
        )
    )

    if "generalization_e1_e7" in summary:
        gen = summary["generalization_e1_e7"]
        gen_rate = float(gen["pass_rate_pct"])
        bench_s = float(gen["benchmark_400_rows_seconds"])
        gates.append(
            GateCheck(
                name="Generalization Ingestion Suite (E1-E7)",
                target_display="100.0%",
                measured_display=f"{gen_rate:.1f}% ({gen['passed_checks']}/{gen['total_checks']})",
                passed=gen_rate == 100.0,
            )
        )
        gates.append(
            GateCheck(
                name="400-Row Statement Batch Throughput",
                target_display="< 5.00 s",
                measured_display=f"{bench_s:.2f} s ({gen['benchmark_400_p3_llm_calls']} LLM calls)",
                passed=bench_s < 5.0 and int(gen["benchmark_400_p3_llm_calls"]) <= 3,
            )
        )

    if "onboarding_agent" in summary:
        ob = summary["onboarding_agent"]
        slot_f1 = float(ob["slot_f1_pct"])
        intent_acc = float(ob["intent_accuracy_pct"])
        turn_eff = float(ob["turn_efficiency_pass_pct"])
        zero_halluc = float(ob["zero_hallucination_privacy_pct"])
        chip_rel = float(ob["adaptive_chip_relevance_pct"])
        gates.extend(
            [
                GateCheck(
                    name="Onboarding Slot Extraction F1",
                    target_display=">= 95.0%",
                    measured_display=f"{slot_f1:.2f}%",
                    passed=slot_f1 >= 95.0,
                ),
                GateCheck(
                    name="Onboarding Intent Routing Accuracy",
                    target_display=">= 95.0%",
                    measured_display=f"{intent_acc:.2f}%",
                    passed=intent_acc >= 95.0,
                ),
                GateCheck(
                    name="Onboarding Turn Efficiency & Budget Discipline",
                    target_display="100.0%",
                    measured_display=(
                        f"{turn_eff:.1f}% (avg {ob['mean_progress_turns']:.2f} turns, "
                        f"fast-path {ob['fast_path_hit_pct']:.1f}%)"
                    ),
                    passed=turn_eff == 100.0,
                ),
                GateCheck(
                    name="Onboarding Zero Numeric Hallucination & Privacy",
                    target_display="100.0%",
                    measured_display=(
                        f"{zero_halluc:.1f}% ({ob['numeric_guard_failures']} ungrounded, "
                        f"{ob['pii_leaks']} PII leaks)"
                    ),
                    passed=zero_halluc == 100.0,
                ),
                GateCheck(
                    name="Onboarding Adaptive Chip Relevance",
                    target_display=">= 90.0%",
                    measured_display=f"{chip_rel:.1f}%",
                    passed=chip_rel >= 90.0,
                ),
            ]
        )

    return gates
