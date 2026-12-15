"use client";

import React, { useMemo, useState } from "react";
import {
  ArrowRight,
  BookmarkCheck,
  CalendarClock,
  Check,
  CheckCircle2,
  Clock,
  Loader2,
  PencilLine,
  PlusCircle,
  Scale,
  SlidersHorizontal,
  X,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { ApiError, cancelAgentAction, confirmAgentAction } from "@/lib/api";
import { formatCategoryName, formatMoney, toNumeric } from "@/lib/format";
import { useI18n } from "@/lib/i18n";
import type { ActionConfirmResponse, ActionProposalCardData } from "@/lib/types";
import { cn } from "@/lib/utils";

interface ActionProposalCardProps {
  token: string;
  proposal: ActionProposalCardData;
  baseCurrency: string;
  onUpdated: (updated: ActionProposalCardData) => void;
  onConfirmed: (res: ActionConfirmResponse) => void;
  onToast: (text: string, tone?: "safe" | "neutral" | "warn") => void;
}

export function ActionProposalCard({
  token,
  proposal,
  baseCurrency,
  onUpdated,
  onConfirmed,
  onToast,
}: ActionProposalCardProps) {
  const { lang, pick } = useI18n();
  const [busyAction, setBusyAction] = useState<"confirm" | "cancel" | null>(null);

  const isExpiredByClock = useMemo(() => {
    if (proposal.status !== "pending") return false;
    const expMs = Date.parse(proposal.expires_at);
    return Number.isFinite(expMs) && Date.now() > expMs;
  }, [proposal.status, proposal.expires_at]);

  const effectiveStatus = isExpiredByClock ? "expired" : proposal.status;
  const preview = proposal.preview ?? {};
  const previewBaseCcy = String(preview.base_currency || baseCurrency).toUpperCase();

  const beforeTotal = preview.safe_to_spend_before_total as string | undefined;
  const afterTotal = preview.safe_to_spend_after_total as string | undefined;
  const beforeDaily = preview.safe_to_spend_before_daily as string | undefined;
  const afterDaily = preview.safe_to_spend_after_daily as string | undefined;
  const deltaTotal = preview.safe_to_spend_delta_total as string | undefined;
  const deltaNum = toNumeric(deltaTotal);

  const actionMeta = useMemo(() => {
    switch (proposal.action_type) {
      case "log_transaction":
        return {
          icon: PlusCircle,
          badge: pick("GHI GIAO DỊCH", "LOG TRANSACTION"),
        };
      case "update_transaction":
        return {
          icon: PencilLine,
          badge: pick("CẬP NHẬT GIAO DỊCH", "UPDATE TRANSACTION"),
        };
      case "upsert_fixed_obligation":
        return {
          icon: CalendarClock,
          badge: pick("CHI CỐ ĐỊNH", "FIXED BILL"),
        };
      case "teach_merchant_rule":
        return {
          icon: BookmarkCheck,
          badge: preview.exclude_from_brand
            ? pick("LOẠI TRỪ NHÓM THƯƠNG HIỆU", "EXCLUDE FROM GROUP")
            : pick("GHI NHỚ QUY TẮC", "REMEMBER RULE"),
        };
      case "reconcile_account_balance":
        return {
          icon: Scale,
          badge: pick("ĐỐI CHIẾU SỐ DƯ", "RECONCILE BALANCE"),
        };
      case "update_budget_profile":
      default:
        return {
          icon: SlidersHorizontal,
          badge: pick("KẾ HOẠCH NGÂN SÁCH", "BUDGET PROFILE"),
        };
    }
  }, [proposal.action_type, preview.exclude_from_brand, pick]);

  const ActionIcon = actionMeta.icon;

  const handleConfirm = async () => {
    if (busyAction || effectiveStatus !== "pending") return;
    setBusyAction("confirm");
    try {
      const res = await confirmAgentAction(token, proposal.id);
      onUpdated(res.proposal);
      onConfirmed(res);
      onToast(
        pick("Đã xác nhận và cập nhật sổ chi tiêu", "Confirmed and updated your ledger"),
        "safe"
      );
    } catch (err) {
      if (err instanceof ApiError && err.status === 410) {
        onUpdated({ ...proposal, status: "expired" });
        onToast(
          pick(
            "Thẻ xác nhận đã hết hạn (30 phút). Hãy nhắn lại để tạo thẻ mới nhé.",
            "This proposal expired after 30 minutes. Ask again to create a fresh one."
          ),
          "warn"
        );
      } else {
        onToast(
          err instanceof Error
            ? err.message
            : pick("Không thể xác nhận thao tác", "Could not confirm action"),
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
      onToast(pick("Đã hủy — sổ chi tiêu không thay đổi", "Cancelled — no changes made"), "neutral");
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
          data-testid="action-proposal-status"
          className="inline-flex items-center gap-1 rounded-full border border-[var(--accent-safe)]/30 bg-[var(--accent-safe)]/10 px-2.5 py-0.5 font-mono text-[10px] font-medium uppercase tracking-[0.08em] text-[var(--accent-safe)]"
        >
          <CheckCircle2 className="h-3 w-3" />
          {pick("Đã xác nhận", "Confirmed")}
        </span>
      );
    }
    if (effectiveStatus === "cancelled") {
      return (
        <span
          data-testid="action-proposal-status"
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
          data-testid="action-proposal-status"
          className="inline-flex items-center gap-1 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-subtle)] px-2.5 py-0.5 font-mono text-[10px] uppercase tracking-[0.08em] text-[var(--fg-muted)]"
        >
          <Clock className="h-3 w-3" />
          {pick("Hết hạn", "Expired")}
        </span>
      );
    }
    return (
      <span
        data-testid="action-proposal-status"
        className="inline-flex items-center gap-1.5 rounded-full border border-[var(--accent-warn)]/40 bg-[var(--accent-warn)]/10 px-2.5 py-0.5 font-mono text-[10px] font-medium uppercase tracking-[0.08em] text-[var(--accent-warn)]"
      >
        <span className="h-1.5 w-1.5 rounded-full bg-[var(--accent-warn)]" />
        {pick("Chờ xác nhận", "Pending")}
      </span>
    );
  };

  const renderDetails = () => {
    if (proposal.action_type === "log_transaction") {
      const amountOrig = String(preview.amount_original ?? "0");
      const ccyOrig = String(preview.currency_original ?? previewBaseCcy);
      const amountBase = String(preview.amount_base ?? amountOrig);
      const merchant = String(preview.merchant ?? "");
      const catSlug = String(preview.category_slug ?? "other_expense");
      const occDate = String(preview.occurred_date ?? "");
      const acctName = preview.account_name ? String(preview.account_name) : null;

      return (
        <div className="space-y-2">
          <div className="flex items-baseline justify-between gap-3">
            <span className="truncate text-sm font-semibold text-[var(--fg-primary)]">
              {merchant}
            </span>
            <span className="font-mono text-base font-semibold tabular-nums whitespace-nowrap text-[var(--fg-primary)]">
              {formatMoney(amountOrig, ccyOrig)}
            </span>
          </div>
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-[var(--fg-secondary)]">
            <span>{formatCategoryName(catSlug, lang)}</span>
            {occDate && (
              <span className="font-mono text-[11px] tabular-nums text-[var(--fg-muted)]">
                {occDate}
              </span>
            )}
            {acctName && (
              <span className="rounded-md border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-1.5 py-0.5 text-[11px]">
                {acctName}
              </span>
            )}
            {ccyOrig.toUpperCase() !== previewBaseCcy && (
              <span className="font-mono text-[11px] tabular-nums whitespace-nowrap text-[var(--fg-muted)]">
                ≈ {formatMoney(amountBase, previewBaseCcy)}
              </span>
            )}
          </div>
        </div>
      );
    }

    if (proposal.action_type === "update_transaction") {
      const beforeObj = (preview.before ?? {}) as Record<string, string | null | undefined>;
      const afterObj = (preview.after ?? {}) as Record<string, string | null | undefined>;
      const ccyOrig = String(preview.currency_original ?? previewBaseCcy);
      const rows: Array<{ label: string; before: string; after: string }> = [];

      if (beforeObj.category_slug !== afterObj.category_slug) {
        rows.push({
          label: pick("Danh mục", "Category"),
          before: formatCategoryName(beforeObj.category_slug, lang),
          after: formatCategoryName(afterObj.category_slug, lang),
        });
      }
      if (beforeObj.tx_type !== afterObj.tx_type) {
        rows.push({
          label: pick("Loại", "Type"),
          before: String(beforeObj.tx_type ?? ""),
          after: String(afterObj.tx_type ?? ""),
        });
      }
      if (beforeObj.merchant !== afterObj.merchant) {
        rows.push({
          label: pick("Cửa hàng", "Merchant"),
          before: String(beforeObj.merchant ?? ""),
          after: String(afterObj.merchant ?? ""),
        });
      }
      if (beforeObj.amount_original !== afterObj.amount_original) {
        rows.push({
          label: pick("Số tiền", "Amount"),
          before: formatMoney(beforeObj.amount_original, ccyOrig),
          after: formatMoney(afterObj.amount_original, ccyOrig),
        });
      }

      return (
        <div className="space-y-2">
          <div className="flex items-center justify-between gap-2 text-xs text-[var(--fg-secondary)]">
            <span className="truncate font-medium text-[var(--fg-primary)]">
              {String(preview.merchant ?? "")}
            </span>
            <span className="font-mono text-[11px] tabular-nums text-[var(--fg-muted)]">
              {String(preview.occurred_date ?? "")}
            </span>
          </div>
          {rows.map((r) => (
            <div
              key={r.label}
              className="flex flex-wrap items-center justify-between gap-2 text-xs"
            >
              <span className="text-[var(--fg-muted)]">{r.label}</span>
              <span className="inline-flex items-center gap-1.5 font-mono tabular-nums text-[var(--fg-primary)]">
                <span className="text-[var(--fg-muted)] line-through">{r.before}</span>
                <ArrowRight className="h-3 w-3 text-[var(--fg-muted)]" />
                <span className="font-medium">{r.after}</span>
              </span>
            </div>
          ))}
          {Boolean(preview.learn_merchant_memory) && (
            <p className="text-[11px] text-[var(--fg-muted)]">
              {pick(
                "AnFlow sẽ tự nhớ phân loại này cho các giao dịch tương tự về sau.",
                "AnFlow will remember this category for future transactions from this merchant."
              )}
            </p>
          )}
        </div>
      );
    }

    if (proposal.action_type === "upsert_fixed_obligation") {
      const obName = String(preview.name ?? "");
      const amt = String(preview.amount ?? "0");
      const ccy = String(preview.currency ?? previewBaseCcy);
      const cadence = String(preview.cadence ?? "monthly");
      const dueDay = Number(preview.due_day ?? 25);
      const fixedBefore = preview.fixed_obligations_before_base as string | undefined;
      const fixedAfter = preview.fixed_obligations_after_base as string | undefined;

      const cadenceLabel =
        lang === "vi"
          ? cadence === "weekly"
            ? "tuần"
            : cadence === "yearly"
              ? "năm"
              : "tháng"
          : cadence;

      return (
        <div className="space-y-2">
          <div className="flex items-baseline justify-between gap-3">
            <span className="truncate text-sm font-semibold text-[var(--fg-primary)]">
              {obName}
            </span>
            <span className="font-mono text-base font-semibold tabular-nums whitespace-nowrap text-[var(--fg-primary)]">
              {formatMoney(amt, ccy)}/{cadenceLabel}
            </span>
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-[var(--fg-secondary)]">
            <span>
              {pick(`Hạn thanh toán: ngày ${dueDay}`, `Due day: ${dueDay}`)}
            </span>
            {fixedBefore !== undefined && fixedAfter !== undefined && (
              <span className="inline-flex items-center gap-1 font-mono text-[11px] tabular-nums whitespace-nowrap">
                {pick("Tổng cố định:", "Fixed total:")}{" "}
                <span className="text-[var(--fg-muted)]">
                  {formatMoney(fixedBefore, previewBaseCcy)}
                </span>
                <ArrowRight className="h-3 w-3 text-[var(--fg-muted)]" />
                <span className="font-medium text-[var(--fg-primary)]">
                  {formatMoney(fixedAfter, previewBaseCcy)}
                </span>
              </span>
            )}
          </div>
        </div>
      );
    }

    if (proposal.action_type === "teach_merchant_rule") {
      const merchantRaw = String(preview.merchant_raw ?? "");
      const displayLabel = preview.display_label ? String(preview.display_label) : null;
      const canonicalBrand = preview.canonical_brand ? String(preview.canonical_brand) : null;
      const excludeBrand = preview.exclude_from_brand ? String(preview.exclude_from_brand) : null;
      const catSlug = preview.category_slug ? String(preview.category_slug) : null;
      const matchedCount = Number(preview.matched_existing_count ?? 0);
      const applyExisting = Boolean(preview.apply_to_existing ?? true);

      return (
        <div className="space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <span className="truncate font-semibold text-[var(--fg-primary)]">
              {merchantRaw}
            </span>
            {excludeBrand ? (
              <span className="rounded-full border border-[var(--accent-warn)]/40 bg-[var(--accent-warn)]/10 px-2 py-0.5 text-[11px] font-medium text-[var(--accent-warn)]">
                {pick(`≠ ${excludeBrand}`, `Exclude from ${excludeBrand}`)}
              </span>
            ) : (
              <span className="inline-flex items-center gap-1.5 text-xs text-[var(--fg-primary)]">
                <ArrowRight className="h-3 w-3 text-[var(--fg-muted)]" />
                <span className="font-semibold">
                  {displayLabel || canonicalBrand || formatCategoryName(catSlug, lang)}
                </span>
              </span>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-[var(--fg-secondary)]">
            {catSlug && <span>{formatCategoryName(catSlug, lang)}</span>}
            {matchedCount > 0 && applyExisting && (
              <span className="font-mono text-[11px] tabular-nums text-[var(--fg-muted)]">
                {pick(
                  `Cập nhật ${matchedCount} giao dịch cũ trong sổ`,
                  `Will update ${matchedCount} existing transaction${matchedCount === 1 ? "" : "s"}`
                )}
              </span>
            )}
          </div>
          <p className="text-[11px] text-[var(--fg-muted)]">
            {excludeBrand
              ? pick(
                  "AnFlow sẽ lưu quy tắc loại trừ để không tự gộp tên sao kê này vào nhóm trên nữa.",
                  "AnFlow will save this exclusion so this descriptor is never grouped here again."
                )
              : pick(
                  "Áp dụng đồng thời cho Trợ lý AI và các lần nạp sao kê sau.",
                  "Applies across both the AI Copilot and future statement imports."
                )}
          </p>
        </div>
      );
    }

    if (proposal.action_type === "reconcile_account_balance") {
      const acctName = String(preview.account_name ?? "");
      const ccy = String(preview.currency ?? previewBaseCcy);
      const prevBal = String(preview.previous_balance ?? "0");
      const actualBal = String(preview.actual_balance ?? "0");
      const driftOrig = String(preview.drift_original ?? "0");

      return (
        <div className="space-y-2">
          <div className="flex items-center justify-between gap-2 text-xs">
            <span className="font-semibold text-[var(--fg-primary)]">{acctName}</span>
            <span className="inline-flex items-center gap-1.5 font-mono tabular-nums whitespace-nowrap text-[var(--fg-primary)]">
              <span className="text-[var(--fg-muted)]">{formatMoney(prevBal, ccy)}</span>
              <ArrowRight className="h-3 w-3 text-[var(--fg-muted)]" />
              <span className="font-semibold">{formatMoney(actualBal, ccy)}</span>
            </span>
          </div>
          <div className="flex items-center justify-between gap-2 text-xs text-[var(--fg-secondary)]">
            <span>{pick("Chênh lệch đối chiếu", "Balance drift")}</span>
            <span className="font-mono text-[11px] font-medium tabular-nums text-[var(--fg-primary)]">
              {formatMoney(driftOrig, ccy, { signed: true })}
            </span>
          </div>
        </div>
      );
    }

    // update_budget_profile
    const changes = (preview.changes ?? {}) as Record<
      string,
      { before?: string | number; after?: string | number }
    >;
    const fieldLabel = (key: string) => {
      if (key === "monthly_income_base") return pick("Thu nhập hàng tháng", "Monthly income");
      if (key === "payday_day") return pick("Ngày nhận lương", "Payday");
      if (key === "savings_goal_base") return pick("Mục tiêu tiết kiệm", "Savings target");
      return key;
    };
    const fmtVal = (key: string, val: string | number | undefined) => {
      if (val === undefined) return "—";
      if (key === "payday_day") return pick(`Ngày ${val}`, `Day ${val}`);
      return formatMoney(val, previewBaseCcy);
    };

    return (
      <div className="space-y-1.5">
        {Object.entries(changes).map(([k, v]) => (
          <div key={k} className="flex items-center justify-between gap-2 text-xs">
            <span className="text-[var(--fg-secondary)]">{fieldLabel(k)}</span>
            <span className="inline-flex items-center gap-1.5 font-mono tabular-nums whitespace-nowrap text-[var(--fg-primary)]">
              <span className="text-[var(--fg-muted)]">{fmtVal(k, v.before)}</span>
              <ArrowRight className="h-3 w-3 text-[var(--fg-muted)]" />
              <span className="font-semibold">{fmtVal(k, v.after)}</span>
            </span>
          </div>
        ))}
      </div>
    );
  };

  return (
    <div
      data-testid="action-proposal-card"
      data-proposal-id={proposal.id}
      data-action-type={proposal.action_type}
      className={cn(
        "rounded-[14px] border bg-[var(--bg-elevated)] p-3.5 space-y-3 transition-colors",
        effectiveStatus === "pending"
          ? "border-[var(--border-strong)]"
          : "border-[var(--border-hairline)] opacity-90"
      )}
    >
      {/* Card Header */}
      <div className="flex items-center justify-between gap-2">
        <span className="inline-flex items-center gap-1.5 font-mono text-[10px] font-semibold uppercase tracking-[0.1em] text-[var(--fg-secondary)]">
          <ActionIcon className="h-3.5 w-3.5 text-[var(--fg-primary)]" />
          {actionMeta.badge}
        </span>
        {statusPill()}
      </div>

      {/* Action Specific Details */}
      {renderDetails()}

      {/* Deterministic Safe-to-Spend Impact Preview */}
      {beforeTotal !== undefined && afterTotal !== undefined && (
        <div
          data-testid="action-proposal-sts-impact"
          className="rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3 py-2 space-y-1"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="micro-label">SAFE-TO-SPEND</span>
            <span className="inline-flex items-center gap-1.5 font-mono text-xs tabular-nums whitespace-nowrap">
              <span className="text-[var(--fg-muted)]">
                {formatMoney(beforeTotal, previewBaseCcy)}
              </span>
              <ArrowRight className="h-3 w-3 text-[var(--fg-muted)]" />
              <span
                className={cn(
                  "font-semibold",
                  deltaNum >= 0 ? "text-[var(--accent-safe)]" : "text-[var(--fg-primary)]"
                )}
              >
                {formatMoney(afterTotal, previewBaseCcy)}
              </span>
            </span>
          </div>
          {beforeDaily !== undefined && afterDaily !== undefined && (
            <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-[var(--fg-muted)]">
              <span>{pick("Định mức mỗi ngày", "Daily allowance")}</span>
              <span className="inline-flex items-center gap-1 font-mono tabular-nums whitespace-nowrap">
                <span>{formatMoney(beforeDaily, previewBaseCcy)}</span>
                <ArrowRight className="h-2.5 w-2.5" />
                <span className="text-[var(--fg-secondary)]">
                  {formatMoney(afterDaily, previewBaseCcy)}/{pick("ngày", "day")}
                </span>
              </span>
            </div>
          )}
        </div>
      )}

      {/* HITL Confirmation Buttons (Strictly >= 44px touch targets) */}
      {effectiveStatus === "pending" && (
        <div className="grid grid-cols-2 gap-2.5 pt-0.5">
          <Button
            type="button"
            variant="outline"
            disabled={busyAction !== null}
            onClick={() => void handleCancel()}
            data-testid="action-proposal-cancel-btn"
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
            disabled={busyAction !== null}
            onClick={() => void handleConfirm()}
            data-testid="action-proposal-confirm-btn"
            className="min-h-[44px] text-xs font-semibold"
          >
            {busyAction === "confirm" ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Check className="h-3.5 w-3.5" />
            )}
            <span>{pick("Xác nhận", "Confirm")}</span>
          </Button>
        </div>
      )}
    </div>
  );
}
