"use client";

import React, { useMemo, useState } from "react";
import {
  AlertTriangle,
  ArrowLeftRight,
  ArrowRight,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock,
  Cpu,
  FileSpreadsheet,
  Filter,
  Loader2,
  ShieldCheck,
  Sparkles,
  X,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { ApiError, cancelAgentAction, confirmAgentAction } from "@/lib/api";
import { formatMoney, toNumeric } from "@/lib/format";
import { resolveCategoryLabel, useI18n } from "@/lib/i18n";
import type {
  ActionConfirmResponse,
  ActionProposalCardData,
  AmbiguousRoleMerchant,
  AmbiguousStatementMerchant,
  CategoryItem,
} from "@/lib/types";
import { cn } from "@/lib/utils";

interface StatementImportProposalCardProps {
  token: string;
  proposal: ActionProposalCardData;
  baseCurrency: string;
  categories: CategoryItem[];
  isSandbox?: boolean;
  onUpdated: (updated: ActionProposalCardData) => void;
  onConfirmed: (res: ActionConfirmResponse) => void;
  onToast: (text: string, tone?: "safe" | "neutral" | "warn") => void;
}

const DEFAULT_QUICK_CATS = [
  "food_dining",
  "groceries",
  "convenience_store",
  "shopping",
  "transport",
  "health_medical",
];

export function StatementImportProposalCard({
  token,
  proposal,
  baseCurrency,
  categories,
  isSandbox = false,
  onUpdated,
  onConfirmed,
  onToast,
}: StatementImportProposalCardProps) {
  const { lang, pick } = useI18n();
  const [busyAction, setBusyAction] = useState<"confirm" | "cancel" | null>(null);
  const [overrides, setOverrides] = useState<Record<string, string>>({});
  const [roleOverrides, setRoleOverrides] = useState<
    Record<string, "expense" | "transfer" | "income" | "refund">
  >({});
  const [amberAcknowledged, setAmberAcknowledged] = useState(false);
  const [auditOpen, setAuditOpen] = useState(false);

  const isExpiredByClock = useMemo(() => {
    if (proposal.status !== "pending") return false;
    const expMs = Date.parse(proposal.expires_at);
    return Number.isFinite(expMs) && Date.now() > expMs;
  }, [proposal.status, proposal.expires_at]);

  const effectiveStatus = isExpiredByClock ? "expired" : proposal.status;
  const preview = proposal.preview ?? {};
  const previewBaseCcy = String(preview.base_currency || baseCurrency).toUpperCase();

  const filenames = Array.isArray(preview.filenames)
    ? (preview.filenames as string[])
    : [];
  const trueExpenseCount = Number(preview.true_expense_count ?? 0);
  const trueExpenseTotal = String(preview.true_expense_total_base ?? "0");
  const incomeCount = Number(preview.income_count ?? 0);
  const incomeTotal = String(preview.income_total_base ?? "0");
  const filteredNonExpenseCount = Number(preview.filtered_non_expense_count ?? 0);
  const alreadyInLedgerCount = Number(preview.already_in_ledger_count ?? 0);
  const ambiguousRoleMerchants = Array.isArray(preview.ambiguous_role_merchants)
    ? (preview.ambiguous_role_merchants as AmbiguousRoleMerchant[]).slice(0, 3)
    : [];
  const ambiguousMerchants = Array.isArray(preview.ambiguous_merchants)
    ? (preview.ambiguous_merchants as AmbiguousStatementMerchant[]).slice(0, 3)
    : [];
  const reconciliation =
    preview.reconciliation && typeof preview.reconciliation === "object"
      ? (preview.reconciliation as {
          mode?: string;
          gate?: string;
          checked_rows?: number;
          mismatched_rows?: number;
          opening_balance?: string | null;
          ending_balance?: string | null;
          expected_delta?: string | null;
          actual_delta?: string | null;
          discrepancy_amount?: string | null;
          suspect_pages?: number[];
          auto_healed_pages?: number[];
          notes?: string[];
        })
      : null;
  const pageProvenance = Array.isArray(preview.page_provenance)
    ? (preview.page_provenance as Array<{
        page_number?: number;
        probe_route?: string;
        final_route?: string;
        cid_corruption_ratio?: number;
        visual_coverage_ratio?: number;
        auto_healed?: boolean;
        schema_profile?: string;
      }>)
    : [];
  const auditTelemetry =
    preview.audit_telemetry && typeof preview.audit_telemetry === "object"
      ? (preview.audit_telemetry as {
          extraction_tier?: string;
          privacy_mode?: string;
          resolution_mode?: string;
          tier0_resolved_count?: number;
          llm_resolved_count?: number;
          resolution_llm_calls?: number;
          extraction_cost_usd?: string;
          resolution_cost_usd?: string;
          total_cost_usd?: string;
          latency_breakdown_ms?: Record<string, number>;
        })
      : null;
  const recGate = reconciliation?.gate || "green";
  const recMode = reconciliation?.mode || "structural_sanity";
  const isAmberReconciliation = recGate === "amber";
  const isVerifiedBalance =
    recGate === "green" &&
    (recMode === "running_balance_chain" || recMode === "period_total");
  const privacyMode = String(preview.privacy_mode || "local_scrubbed_only");

  const beforeTotal = preview.safe_to_spend_before_total as string | undefined;
  const afterTotal = preview.safe_to_spend_after_total as string | undefined;
  const deltaTotal = preview.safe_to_spend_delta_total as string | undefined;
  const deltaNum = toNumeric(deltaTotal);
  const showStsImpact =
    beforeTotal !== undefined &&
    afterTotal !== undefined &&
    Math.abs(deltaNum) > 0.01;

  const executedImported = Number(
    proposal.executed_result?.imported_transactions_count ?? 0
  );

  const handleToggleOverride = (merchantKey: string, slug: string) => {
    setOverrides((prev) => {
      if (prev[merchantKey] === slug) {
        const next = { ...prev };
        delete next[merchantKey];
        return next;
      }
      return { ...prev, [merchantKey]: slug };
    });
  };

  const handleToggleRoleOverride = (
    merchantKey: string,
    role: "expense" | "transfer",
    currentTxType: string
  ) => {
    setRoleOverrides((prev) => {
      if (role === currentTxType) {
        const next = { ...prev };
        delete next[merchantKey];
        return next;
      }
      return { ...prev, [merchantKey]: role };
    });
  };

  const handleConfirm = async () => {
    if (busyAction || effectiveStatus !== "pending") return;
    setBusyAction("confirm");
    try {
      const res = await confirmAgentAction(token, proposal.id, {
        category_overrides: overrides,
        role_overrides: roleOverrides,
        acknowledged_reconciliation_warning: isAmberReconciliation ? amberAcknowledged : false,
      });
      onUpdated(res.proposal);
      onConfirmed(res);
      const count = Number(
        res.executed_result?.imported_transactions_count ?? trueExpenseCount
      );
      onToast(
        pick(
          `Đã nạp ${count} giao dịch vào sổ chi tiêu`,
          `Imported ${count} transaction${count !== 1 ? "s" : ""} into your ledger`
        ),
        "safe"
      );
    } catch (err) {
      if (err instanceof ApiError && err.status === 410) {
        onUpdated({ ...proposal, status: "expired" });
        onToast(
          pick(
            "Thẻ nạp sao kê đã hết hạn. Hãy đính kèm lại tệp để tạo thẻ mới nhé.",
            "This import proposal expired. Re-attach the file to create a fresh one."
          ),
          "warn"
        );
      } else {
        onToast(
          err instanceof Error
            ? err.message
            : pick("Không thể nạp sao kê lúc này", "Could not confirm statement import"),
          "warn"
        );
      }
    } finally {
      setBusyAction(null);
    }
  };

  const handleCancel = async () => {
    if (busyAction || effectiveStatus !== "pending") return;
    setBusyAction("cancel");
    try {
      const updated = await cancelAgentAction(token, proposal.id);
      onUpdated(updated);
      onToast(
        pick("Đã hủy nạp sao kê — sổ chi tiêu không thay đổi", "Import cancelled — no changes made"),
        "neutral"
      );
    } catch (err) {
      onToast(
        err instanceof Error
          ? err.message
          : pick("Không thể hủy thao tác", "Could not cancel action"),
        "warn"
      );
    } finally {
      setBusyAction(null);
    }
  };

  const statusPill = () => {
    if (effectiveStatus === "confirmed") {
      return (
        <span
          data-testid="statement-proposal-status"
          className="inline-flex items-center gap-1 rounded-full border border-[var(--accent-safe)]/30 bg-[var(--accent-safe)]/10 px-2.5 py-0.5 font-mono text-[10px] font-medium uppercase tracking-[0.08em] text-[var(--accent-safe)]"
        >
          <CheckCircle2 className="h-3 w-3" />
          {pick("Đã nạp", "Imported")}
        </span>
      );
    }
    if (effectiveStatus === "cancelled") {
      return (
        <span
          data-testid="statement-proposal-status"
          className="inline-flex items-center gap-1 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-subtle)] px-2.5 py-0.5 font-mono text-[10px] uppercase tracking-[0.08em] text-[var(--fg-muted)]"
        >
          <X className="h-3 w-3" />
          {pick("Đã hủy", "Cancelled")}
        </span>
      );
    }
    if (effectiveStatus === "expired") {
      return (
        <span
          data-testid="statement-proposal-status"
          className="inline-flex items-center gap-1 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-subtle)] px-2.5 py-0.5 font-mono text-[10px] uppercase tracking-[0.08em] text-[var(--fg-muted)]"
        >
          <Clock className="h-3 w-3" />
          {pick("Hết hạn", "Expired")}
        </span>
      );
    }
    return (
      <span
        data-testid="statement-proposal-status"
        className="inline-flex items-center gap-1.5 rounded-full border border-[var(--accent-warn)]/40 bg-[var(--accent-warn)]/10 px-2.5 py-0.5 font-mono text-[10px] font-medium uppercase tracking-[0.08em] text-[var(--accent-warn)]"
      >
        <span className="h-1.5 w-1.5 rounded-full bg-[var(--accent-warn)]" />
        {pick("Chờ xác nhận", "Pending")}
      </span>
    );
  };

  return (
    <div
      data-testid="statement-import-proposal-card"
      data-proposal-id={proposal.id}
      className={cn(
        "rounded-[14px] border bg-[var(--bg-elevated)] p-3.5 space-y-3 transition-colors",
        effectiveStatus === "pending"
          ? "border-[var(--border-strong)]"
          : "border-[var(--border-hairline)] opacity-90"
      )}
    >
      {/* Header */}
      <div className="flex items-center justify-between gap-2">
        <span className="inline-flex min-w-0 items-center gap-1.5 font-mono text-[10px] font-semibold uppercase tracking-[0.1em] text-[var(--fg-secondary)]">
          <FileSpreadsheet className="h-3.5 w-3.5 shrink-0 text-[var(--fg-primary)]" />
          <span className="truncate">
            {pick("NẠP SAO KÊ", "IMPORT STATEMENT")}
          </span>
        </span>
        {statusPill()}
      </div>

      {/* File chips */}
      {filenames.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5">
          {filenames.map((fn) => (
            <span
              key={fn}
              className="max-w-full truncate rounded-md border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-2 py-0.5 font-mono text-[11px] text-[var(--fg-secondary)]"
            >
              {fn}
            </span>
          ))}
          {isVerifiedBalance && (
            <span
              data-testid="statement-reconciliation-verified"
              className="inline-flex items-center gap-1 rounded-full border border-[var(--accent-safe)]/30 bg-[var(--accent-safe)]/10 px-2 py-0.5 text-[11px] font-medium text-[var(--accent-safe)]"
            >
              <ShieldCheck className="h-3 w-3" />
              {pick("Khớp số dư 100%", "Balance verified")}
            </span>
          )}
        </div>
      )}

      {/* Amber Reconciliation Discrepancy Warning + Required Acknowledgement */}
      {isAmberReconciliation && (
        <div
          data-testid="statement-reconciliation-amber"
          className="space-y-2 rounded-[10px] border border-[var(--accent-warn)]/40 bg-[var(--accent-warn)]/10 px-3 py-2.5 text-xs"
        >
          <div className="flex items-start gap-2">
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[var(--accent-warn)]" />
            <div className="space-y-0.5 text-[var(--fg-primary)]">
              <p className="font-semibold">
                {pick("Phát hiện chênh lệch đối soát số dư", "Balance reconciliation discrepancy")}
              </p>
              <p className="text-[11px] text-[var(--fg-secondary)]">
                {reconciliation?.discrepancy_amount
                  ? pick(
                      `Chênh lệch ${formatMoney(reconciliation.discrepancy_amount, previewBaseCcy)}${
                        reconciliation.suspect_pages && reconciliation.suspect_pages.length > 0
                          ? ` quanh trang ${reconciliation.suspect_pages.join(", ")}`
                          : ""
                      } (có thể do giao dịch đang chờ xử lý hoặc thiếu dòng).`,
                      `Discrepancy of ${formatMoney(reconciliation.discrepancy_amount, previewBaseCcy)}${
                        reconciliation.suspect_pages && reconciliation.suspect_pages.length > 0
                          ? ` near page ${reconciliation.suspect_pages.join(", ")}`
                          : ""
                      } (may be due to a pending hold or missing row).`
                    )
                  : pick(
                      "Một phần chuỗi số dư không khớp hoàn toàn — vui lòng kiểm tra lại trước khi nạp.",
                      "Part of the running balance chain did not reconcile — please double-check before importing."
                    )}
              </p>
            </div>
          </div>
          {effectiveStatus === "pending" && (
            <label className="flex cursor-pointer items-center gap-2 pt-0.5 text-[11px] font-medium text-[var(--fg-primary)]">
              <input
                type="checkbox"
                checked={amberAcknowledged}
                onChange={(e) => setAmberAcknowledged(e.target.checked)}
                data-testid="statement-amber-ack-checkbox"
                className="h-4 w-4 accent-[var(--fg-primary)]"
              />
              <span>
                {pick(
                  "Mình đã kiểm tra phần chênh lệch và vẫn muốn nạp",
                  "I reviewed the discrepancy and want to import anyway"
                )}
              </span>
            </label>
          )}
        </div>
      )}

      {/* Subtle Tiered Privacy Notice when Visual PDF extraction was used */}
      {privacyMode === "visual_redacted_zdr" && (
        <p className="text-[11px] text-[var(--fg-muted)]">
          {pick(
            "Một số trang PDF dạng ảnh/font đặc biệt đã được đọc bằng chế độ thị giác (đã che vùng thông tin nhạy cảm & không lưu tệp gốc).",
            "Some image/special-font PDF pages were read using visual mode (sensitive regions masked, zero raw-file retention)."
          )}
        </p>
      )}

      {/* Exact Decimal Summary Grid */}
      <div className="grid grid-cols-2 gap-2">
        <div className="rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3 py-2.5">
          <p className="text-[11px] font-medium text-[var(--fg-muted)]">
            {pick("Chi tiêu thật", "Real expenses")}
          </p>
          <p
            data-testid="statement-true-expense-total"
            className="money-num mt-0.5 text-base font-semibold text-[var(--fg-primary)]"
          >
            {formatMoney(trueExpenseTotal, previewBaseCcy)}
          </p>
          <p className="money-num mt-0.5 text-[11px] text-[var(--fg-secondary)]">
            {pick(`${trueExpenseCount} giao dịch`, `${trueExpenseCount} tx`)}
          </p>
        </div>

        <div className="rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3 py-2.5">
          <div className="flex items-center gap-1 text-[11px] font-medium text-[var(--fg-muted)]">
            <Filter className="h-3 w-3 shrink-0" />
            <span>{pick("Đã tự lọc", "Auto-filtered")}</span>
          </div>
          <p
            data-testid="statement-filtered-count"
            className="money-num mt-0.5 text-base font-semibold text-[var(--fg-primary)]"
          >
            {pick(`${filteredNonExpenseCount} dòng`, `${filteredNonExpenseCount} rows`)}
          </p>
          <p className="mt-0.5 truncate text-[11px] text-[var(--fg-muted)]">
            {pick("Nạp ví · Nội bộ · Điểm", "Top-up · Transfer · Pts")}
          </p>
        </div>
      </div>

      {incomeCount > 0 && (
        <p className="text-xs text-[var(--fg-secondary)]">
          {pick("Thu nhập phát hiện: ", "Income detected: ")}
          <span className="money-num font-medium text-[var(--accent-safe)]">
            +{formatMoney(incomeTotal, previewBaseCcy)}
          </span>{" "}
          <span className="text-[var(--fg-muted)]">
            ({pick(`${incomeCount} khoản`, `${incomeCount} item${incomeCount !== 1 ? "s" : ""}`)})
          </span>
        </p>
      )}

      {alreadyInLedgerCount > 0 && (
        <p
          data-testid="statement-already-in-ledger"
          className="text-xs text-[var(--fg-secondary)]"
        >
          {pick(
            `Đã có ${alreadyInLedgerCount} giao dịch trùng trong sổ — sẽ tự bỏ qua khi nạp.`,
            `${alreadyInLedgerCount} duplicate row${alreadyInLedgerCount !== 1 ? "s" : ""} already in your ledger will be skipped automatically.`
          )}
        </p>
      )}

      {/* Optional Quick Role Toggle (Real Expense vs Card Repayment / Internal Transfer) */}
      {effectiveStatus === "pending" && ambiguousRoleMerchants.length > 0 && (
        <div
          data-testid="statement-ambiguous-roles"
          className="space-y-2.5 rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-3"
        >
          <div className="flex items-center gap-1.5">
            <ArrowLeftRight className="h-3.5 w-3.5 text-[var(--fg-primary)]" />
            <span className="text-xs font-medium text-[var(--fg-primary)]">
              {pick(
                "Xác nhận nhanh giao dịch chuyển khoản / trả thẻ (không bắt buộc)",
                "Quick-check transfers vs real expenses (optional)"
              )}
            </span>
          </div>

          <div className="divide-y divide-[var(--border-hairline)]">
            {ambiguousRoleMerchants.map((m) => {
              const effRole = roleOverrides[m.merchant_key] ?? m.current_tx_type;
              return (
                <div
                  key={m.merchant_key}
                  className="space-y-2 py-2.5 first:pt-0 last:pb-0"
                >
                  <div className="flex items-baseline justify-between gap-2">
                    <span className="truncate text-xs font-semibold text-[var(--fg-primary)]">
                      {m.merchant_display}
                    </span>
                    <span className="money-num shrink-0 text-[11px] text-[var(--fg-secondary)]">
                      {m.tx_count}× · {formatMoney(m.total_amount_base, previewBaseCcy)}
                    </span>
                  </div>
                  <div className="grid grid-cols-2 gap-1.5">
                    <button
                      type="button"
                      onClick={() =>
                        handleToggleRoleOverride(m.merchant_key, "expense", m.current_tx_type)
                      }
                      data-testid={`statement-role-${m.merchant_key}-expense`}
                      className={cn(
                        "min-h-[44px] rounded-full border px-3 text-xs font-medium transition-colors",
                        effRole === "expense"
                          ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                          : "border-[var(--border-hairline)] bg-[var(--bg-elevated)] text-[var(--fg-secondary)] hover:border-[var(--border-strong)]"
                      )}
                    >
                      {pick("Chi tiêu thật", "Real expense")}
                    </button>
                    <button
                      type="button"
                      onClick={() =>
                        handleToggleRoleOverride(m.merchant_key, "transfer", m.current_tx_type)
                      }
                      data-testid={`statement-role-${m.merchant_key}-transfer`}
                      className={cn(
                        "min-h-[44px] rounded-full border px-3 text-xs font-medium transition-colors",
                        effRole === "transfer"
                          ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                          : "border-[var(--border-hairline)] bg-[var(--bg-elevated)] text-[var(--fg-secondary)] hover:border-[var(--border-strong)]"
                      )}
                    >
                      {pick("Trả thẻ / Nội bộ", "Transfer / Card pay")}
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* Optional Quick Category Tagging for 1-3 Ambiguous Merchants */}
      {effectiveStatus === "pending" && ambiguousMerchants.length > 0 && (
        <div
          data-testid="statement-ambiguous-merchants"
          className="space-y-2.5 rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-3"
        >
          <div className="flex items-center gap-1.5">
            <Sparkles className="h-3.5 w-3.5 text-[var(--accent-safe)]" />
            <span className="text-xs font-medium text-[var(--fg-primary)]">
              {pick(
                "Chọn nhanh danh mục để AnFlow tự nhớ (không bắt buộc)",
                "Quick-tag unfamiliar merchants (optional)"
              )}
            </span>
          </div>

          <div className="divide-y divide-[var(--border-hairline)]">
            {ambiguousMerchants.map((m) => {
              const selectedSlug = overrides[m.merchant_key];
              const chipSlugs =
                m.suggested_categories && m.suggested_categories.length > 0
                  ? m.suggested_categories.slice(0, 5)
                  : DEFAULT_QUICK_CATS.slice(0, 5);
              return (
                <div
                  key={m.merchant_key}
                  className="space-y-2 py-2.5 first:pt-0 last:pb-0"
                >
                  <div className="flex items-baseline justify-between gap-2">
                    <span className="truncate text-xs font-semibold text-[var(--fg-primary)]">
                      {m.merchant_display}
                    </span>
                    <span className="money-num shrink-0 text-[11px] text-[var(--fg-secondary)]">
                      {m.tx_count}× · {formatMoney(m.total_amount_base, previewBaseCcy)}
                    </span>
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {chipSlugs.map((slug) => {
                      const active = selectedSlug === slug;
                      return (
                        <button
                          key={slug}
                          type="button"
                          onClick={() => handleToggleOverride(m.merchant_key, slug)}
                          data-testid={`statement-override-${m.merchant_key}-${slug}`}
                          className={cn(
                            "min-h-[44px] rounded-full border px-3 text-xs font-medium transition-colors",
                            active
                              ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                              : "border-[var(--border-hairline)] bg-[var(--bg-elevated)] text-[var(--fg-secondary)] hover:border-[var(--border-strong)]"
                          )}
                        >
                          {resolveCategoryLabel(slug, lang, categories)}
                        </button>
                      );
                    })}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* Safe-to-Spend Impact (when in paycheck_cycle mode and cycle expenses changed) */}
      {showStsImpact && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3 py-2">
          <span className="micro-label">SAFE-TO-SPEND</span>
          <span className="inline-flex items-center gap-1.5 font-mono text-xs tabular-nums whitespace-nowrap">
            <span className="text-[var(--fg-muted)]">
              {formatMoney(beforeTotal, previewBaseCcy)}
            </span>
            <ArrowRight className="h-3 w-3 text-[var(--fg-muted)]" />
            <span className="font-semibold text-[var(--fg-primary)]">
              {formatMoney(afterTotal, previewBaseCcy)}
            </span>
          </span>
        </div>
      )}

      {effectiveStatus === "confirmed" && executedImported > 0 && (
        <p className="text-xs font-medium text-[var(--accent-safe)]">
          {pick(
            `Đã nạp thành công ${executedImported} giao dịch vào sổ.`,
            `Successfully imported ${executedImported} transactions.`
          )}
        </p>
      )}

      {/* Sandbox-Only Engineering Audit Drawer (STRICTLY hidden in Production Consumer UX!) */}
      {isSandbox && (
        <div className="space-y-2 pt-1">
          <button
            type="button"
            onClick={() => setAuditOpen((prev) => !prev)}
            data-testid="statement-audit-drawer-toggle"
            className="inline-flex min-h-[44px] max-w-full items-center gap-1.5 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3 py-1 font-mono text-[10px] uppercase tracking-[0.08em] text-[var(--fg-secondary)] transition-colors hover:border-[var(--border-strong)] hover:text-[var(--fg-primary)]"
          >
            <Cpu className="h-3.5 w-3.5 shrink-0 text-[var(--accent-safe)]" />
            <span className="truncate">
              ENGINEERING AUDIT ·{" "}
              {String(auditTelemetry?.resolution_mode || preview.resolution_mode || "hybrid")}
              {auditTelemetry?.total_cost_usd !== undefined
                ? ` · $${Number(auditTelemetry.total_cost_usd).toFixed(4)}`
                : ""}
              {auditTelemetry?.latency_breakdown_ms?.end_to_end_ms !== undefined
                ? ` · ${auditTelemetry.latency_breakdown_ms.end_to_end_ms}MS`
                : ""}
            </span>
            {auditOpen ? (
              <ChevronUp className="h-3.5 w-3.5 shrink-0 text-[var(--fg-muted)]" />
            ) : (
              <ChevronDown className="h-3.5 w-3.5 shrink-0 text-[var(--fg-muted)]" />
            )}
          </button>

          {auditOpen && (
            <div
              data-testid="statement-engineering-audit-drawer"
              className="space-y-2.5 rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-3 font-mono text-[11px]"
            >
              {/* Pipeline Telemetry Summary */}
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
                <div>
                  <span className="micro-label block">PRIVACY MODE</span>
                  <span className="text-[var(--fg-primary)]">{privacyMode}</span>
                </div>
                <div>
                  <span className="micro-label block">RESOLUTION</span>
                  <span className="text-[var(--fg-primary)]">
                    {String(auditTelemetry?.resolution_mode || preview.resolution_mode || "hybrid")}{" "}
                    (T0: {Number(auditTelemetry?.tier0_resolved_count ?? preview.tier0_resolved_count ?? 0)} /
                    LLM: {Number(auditTelemetry?.llm_resolved_count ?? preview.llm_resolved_count ?? 0)})
                  </span>
                </div>
                <div>
                  <span className="micro-label block">COST (USD)</span>
                  <span className="tabular-nums text-[var(--fg-primary)]">
                    ${auditTelemetry?.total_cost_usd ?? "0.000000"}
                  </span>
                </div>
              </div>

              {/* Deterministic Decimal Accounting Verifier */}
              {reconciliation && (
                <div className="space-y-1 rounded-[8px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-2.5">
                  <span className="micro-label block">
                    DECIMAL VERIFIER · {String(reconciliation.mode || "structural_sanity")} · GATE:{" "}
                    {String(reconciliation.gate || "green").toUpperCase()}
                  </span>
                  <div className="flex flex-wrap gap-x-4 gap-y-1 text-[10px] text-[var(--fg-secondary)]">
                    <span>CHECKED: {reconciliation.checked_rows ?? 0}</span>
                    <span>MISMATCH: {reconciliation.mismatched_rows ?? 0}</span>
                    {reconciliation.opening_balance && reconciliation.ending_balance && (
                      <span>
                        BAL: {reconciliation.opening_balance} → {reconciliation.ending_balance}
                      </span>
                    )}
                    {reconciliation.discrepancy_amount !== undefined &&
                      reconciliation.discrepancy_amount !== null && (
                        <span>DELTA: {reconciliation.discrepancy_amount}</span>
                      )}
                    {reconciliation.auto_healed_pages &&
                      reconciliation.auto_healed_pages.length > 0 && (
                        <span className="text-[var(--accent-safe)]">
                          AUTO-HEALED PAGES: {reconciliation.auto_healed_pages.join(", ")}
                        </span>
                      )}
                  </div>
                </div>
              )}

              {/* Per-Page Extraction Provenance */}
              {pageProvenance.length > 0 && (
                <div className="space-y-1">
                  <span className="micro-label block">
                    PER-PAGE EXTRACTION PROVENANCE ({pageProvenance.length})
                  </span>
                  <div className="max-h-36 overflow-auto rounded-[8px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)]">
                    <table className="w-full text-left text-[10px]">
                      <thead className="border-b border-[var(--border-hairline)] text-[var(--fg-muted)]">
                        <tr>
                          <th className="px-2 py-1">PG</th>
                          <th className="px-2 py-1">FINAL ROUTE</th>
                          <th className="px-2 py-1">CID</th>
                          <th className="px-2 py-1">HEAL</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-[var(--border-hairline)] text-[var(--fg-primary)]">
                        {pageProvenance.slice(0, 40).map((pg, i) => (
                          <tr key={i}>
                            <td className="px-2 py-1 tabular-nums">{pg.page_number ?? i + 1}</td>
                            <td className="px-2 py-1">
                              {pg.final_route || pg.schema_profile || "unknown"}
                            </td>
                            <td className="px-2 py-1 tabular-nums">
                              {pg.cid_corruption_ratio !== undefined
                                ? pg.cid_corruption_ratio.toFixed(3)
                                : "—"}
                            </td>
                            <td className="px-2 py-1">
                              {pg.auto_healed ? "YES" : "—"}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}

              {/* Stage Latency Breakdown */}
              {auditTelemetry?.latency_breakdown_ms &&
                Object.keys(auditTelemetry.latency_breakdown_ms).length > 0 && (
                  <div className="flex flex-wrap gap-1.5 text-[10px] text-[var(--fg-secondary)]">
                    {Object.entries(auditTelemetry.latency_breakdown_ms).map(([k, v]) => (
                      <span
                        key={k}
                        className="rounded-md border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-2 py-0.5 tabular-nums"
                      >
                        {k}: {v}ms
                      </span>
                    ))}
                  </div>
                )}
            </div>
          )}
        </div>
      )}

      {/* Confirm / Cancel Buttons (>= 44px touch targets) */}
      {effectiveStatus === "pending" && (
        <div className="grid grid-cols-2 gap-2.5 pt-0.5">
          <Button
            type="button"
            variant="outline"
            disabled={busyAction !== null}
            onClick={() => void handleCancel()}
            data-testid="statement-proposal-cancel-btn"
            className="min-h-[44px] text-xs font-medium"
          >
            {busyAction === "cancel" ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <X className="h-3.5 w-3.5" />
            )}
            <span>{pick("Hủy", "Cancel")}</span>
          </Button>
          <Button
            type="button"
            disabled={busyAction !== null || (isAmberReconciliation && !amberAcknowledged)}
            onClick={() => void handleConfirm()}
            data-testid="statement-proposal-confirm-btn"
            className="min-h-[44px] text-xs font-semibold"
          >
            {busyAction === "confirm" ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Check className="h-3.5 w-3.5" />
            )}
            <span>{pick("Xác nhận nạp", "Confirm import")}</span>
          </Button>
        </div>
      )}
    </div>
  );
}
