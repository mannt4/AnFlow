"use client";

import React, { useEffect, useState } from "react";
import { ShieldAlert, ArrowLeftRight, Layers, Check } from "lucide-react";
import {
  Drawer,
  DrawerContent,
  DrawerDescription,
  DrawerHeader,
  DrawerTitle,
} from "@/components/ui/drawer";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { confirmHitlItem, updateTransaction } from "@/lib/api";
import {
  convertCurrencyDisplay,
  formatChannelTag,
  formatDateTimeReadable,
  formatMoney,
} from "@/lib/format";
import {
  localizeMerchantName,
  localizeTxType,
  resolveCategoryLabel,
  useI18n,
} from "@/lib/i18n";
import type {
  CategoryItem,
  HITLFeedbackResult,
  TransactionItem,
} from "@/lib/types";
import { cn } from "@/lib/utils";

interface TransactionDetailSheetProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  token: string;
  transaction: TransactionItem | null;
  categories: CategoryItem[];
  baseCurrency: string;
  jpyToVndRate: number;
  userTimezone?: string;
  showTelemetry?: boolean;
  onUpdated: (tx: TransactionItem) => void;
  onConfirmed?: (txId: string, res: HITLFeedbackResult) => Promise<void> | void;
  onOpenParseError: (tx: TransactionItem) => void;
}

export function TransactionDetailSheet({
  open,
  onOpenChange,
  token,
  transaction,
  categories,
  baseCurrency,
  jpyToVndRate,
  userTimezone,
  showTelemetry = false,
  onUpdated,
  onConfirmed,
  onOpenParseError,
}: TransactionDetailSheetProps) {
  const { lang, pick } = useI18n();
  const [savingCatId, setSavingCatId] = useState<string | null>(null);
  const [merchantDraft, setMerchantDraft] = useState("");
  const [savingMerchant, setSavingMerchant] = useState(false);
  const [confirming, setConfirming] = useState(false);

  useEffect(() => {
    if (transaction) {
      setMerchantDraft(
        transaction.merchant_normalized || transaction.merchant_raw_sanitized || ""
      );
    }
  }, [transaction]);

  if (!transaction) return null;

  const mergedCount = Number(transaction.metadata_json?.merged_count ?? 0);
  const extractionTier = String(
    transaction.metadata_json?.extraction_tier ?? "template"
  );
  const convertedVal = convertCurrencyDisplay(
    transaction.amount_original,
    transaction.currency_original,
    baseCurrency,
    jpyToVndRate
  );
  const showConverted =
    transaction.currency_original.toUpperCase() !== baseCurrency.toUpperCase();

  const editableCategories = categories.filter((c) =>
    transaction.tx_type === "income"
      ? c.kind === "income"
      : transaction.tx_type === "transfer"
        ? c.kind === "transfer"
        : c.kind === "expense"
  );

  const currentMerchantRaw =
    transaction.merchant_normalized || transaction.merchant_raw_sanitized || "";
  const displayTitle = localizeMerchantName(
    currentMerchantRaw,
    transaction.tx_type,
    lang
  );
  const merchantDirty =
    merchantDraft.trim().length > 0 && merchantDraft.trim() !== currentMerchantRaw.trim();
  const needsReview = transaction.status === "needs_review";

  const handleCategoryChange = async (cat: CategoryItem) => {
    setSavingCatId(cat.id);
    try {
      const updated = await updateTransaction(token, transaction.id, {
        category_id: cat.id,
      });
      onUpdated(updated);
    } finally {
      setSavingCatId(null);
    }
  };

  const handleSaveMerchant = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleaned = merchantDraft.trim();
    if (!cleaned || cleaned === currentMerchantRaw.trim()) return;
    setSavingMerchant(true);
    try {
      const updated = await updateTransaction(token, transaction.id, {
        merchant_normalized: cleaned,
      });
      onUpdated(updated);
    } finally {
      setSavingMerchant(false);
    }
  };

  const handleConfirmNow = async () => {
    setConfirming(true);
    try {
      const cleanedMerchant = merchantDraft.trim();
      const res = await confirmHitlItem(token, transaction.id, {
        category_id: transaction.category_id ?? undefined,
        category_slug: transaction.category_slug ?? undefined,
        tx_type: transaction.tx_type,
        merchant_normalized:
          cleanedMerchant && cleanedMerchant !== currentMerchantRaw.trim()
            ? cleanedMerchant
            : undefined,
      });
      await onConfirmed?.(transaction.id, res);
      onOpenChange(false);
    } finally {
      setConfirming(false);
    }
  };

  return (
    <Drawer open={open} onOpenChange={onOpenChange}>
      <DrawerContent>
        <DrawerHeader>
          <div className="flex flex-wrap items-center gap-1.5">
            <Badge variant="default">
              {formatChannelTag(transaction.source_channel, lang)}
            </Badge>
            {showTelemetry && (
              <Badge variant={extractionTier === "template" ? "safe" : "outline"}>
                {extractionTier === "template" ? "TIER 1 · $0" : "MULTIMODAL LLM"}
              </Badge>
            )}
            {mergedCount >= 2 && (
              <Badge variant="outline">
                <Layers className="h-3 w-3" />
                {pick(`${mergedCount} gộp`, `${mergedCount} merged`)}
              </Badge>
            )}
            {transaction.tx_type === "transfer" && transaction.transfer_group_id && (
              <Badge variant="outline">
                <ArrowLeftRight className="h-3 w-3" />
                {pick("Chuyển khoản liên kết", "Linked transfer")}
              </Badge>
            )}
          </div>
          <DrawerTitle className="mt-1 text-lg">{displayTitle}</DrawerTitle>
          <DrawerDescription className="font-mono text-xs">
            {formatDateTimeReadable(transaction.occurred_at, userTimezone, lang)}
          </DrawerDescription>
        </DrawerHeader>

        <div className="space-y-4">
          {/* Amount readout */}
          <div className="rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-4">
            <span className="text-xs font-medium text-[var(--fg-muted)] block">
              {pick("Số tiền đã ghi", "Recorded amount")}
            </span>
            <div className="mt-1 flex items-baseline justify-between gap-2">
              <span className="money-num text-3xl font-semibold text-[var(--fg-primary)]">
                {transaction.tx_type === "income" || transaction.tx_type === "adjustment"
                  ? formatMoney(transaction.amount_original, transaction.currency_original, {
                      signed: true,
                    })
                  : formatMoney(transaction.amount_original, transaction.currency_original)}
              </span>
              {showConverted && (
                <span className="money-num text-xs text-[var(--fg-muted)]">
                  ≈ {formatMoney(convertedVal, baseCurrency)}
                </span>
              )}
            </div>

            <div
              className={cn(
                "mt-3 grid gap-2 border-t border-[var(--border-hairline)] pt-2.5",
                showTelemetry ? "grid-cols-3" : "grid-cols-2"
              )}
            >
              <div>
                <p className="text-[11px] font-medium text-[var(--fg-muted)]">
                  {pick("Loại", "Type")}
                </p>
                <p className="mt-0.5 text-xs font-semibold text-[var(--fg-primary)]">
                  {localizeTxType(transaction.tx_type, lang)}
                </p>
              </div>
              {showTelemetry && (
                <div>
                  <p className="text-[11px] font-medium text-[var(--fg-muted)]">
                    {pick("Độ tin cậy", "Confidence")}
                  </p>
                  <p className="mt-0.5 font-mono text-xs tabular-nums text-[var(--fg-primary)]">
                    {Math.round(transaction.confidence_score * 100)}%
                  </p>
                </div>
              )}
              <div>
                <p className="text-[11px] font-medium text-[var(--fg-muted)]">
                  {pick("Trạng thái", "Status")}
                </p>
                <p
                  className={cn(
                    "mt-0.5 text-xs font-semibold",
                    needsReview
                      ? "text-[var(--accent-warn)]"
                      : "text-[var(--accent-safe)]"
                  )}
                >
                  {needsReview
                    ? pick("Cần xác nhận", "Needs confirmation")
                    : pick("Đã xác nhận", "Confirmed")}
                </p>
              </div>
            </div>
          </div>

          {/* Direct 1-tap Confirm button when status === "needs_review" */}
          {needsReview && (
            <Button
              type="button"
              size="default"
              disabled={confirming}
              onClick={() => void handleConfirmNow()}
              data-testid="detail-confirm-hitl-btn"
              className="w-full text-xs font-semibold"
            >
              <Check className="h-4 w-4" />
              {confirming
                ? pick("Đang xác nhận...", "Confirming...")
                : pick("Xác nhận giao dịch này", "Confirm this transaction")}
            </Button>
          )}

          {/* Editable Merchant Name */}
          <form onSubmit={handleSaveMerchant} className="space-y-1.5">
            <label
              htmlFor="tx-merchant-input"
              className="block text-xs font-medium text-[var(--fg-secondary)]"
            >
              {pick("Tên cửa hàng / ghi chú", "Merchant / note")}
            </label>
            <div className="flex items-center gap-2">
              <Input
                id="tx-merchant-input"
                value={merchantDraft}
                onChange={(e) => setMerchantDraft(e.target.value)}
                data-testid="detail-merchant-input"
                placeholder={pick("Nhập tên cửa hàng...", "Enter merchant name...")}
              />
              {merchantDirty && (
                <Button
                  type="submit"
                  size="sm"
                  disabled={savingMerchant}
                  data-testid="detail-save-merchant-btn"
                  className="shrink-0 text-xs font-semibold"
                >
                  {savingMerchant ? "..." : pick("Lưu", "Save")}
                </Button>
              )}
            </div>
          </form>

          {/* 1-tap Localized Category Update */}
          <div className="space-y-2">
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs font-medium text-[var(--fg-secondary)]">
                {pick("Danh mục", "Category")}
              </span>
              <span className="text-xs font-medium text-[var(--fg-primary)]">
                {resolveCategoryLabel(transaction.category_slug, lang, categories)}
              </span>
            </div>
            <div className="flex flex-wrap gap-2">
              {editableCategories.slice(0, 12).map((cat) => {
                const selected = cat.id === transaction.category_id;
                return (
                  <button
                    key={cat.id}
                    type="button"
                    disabled={savingCatId !== null}
                    onClick={() => void handleCategoryChange(cat)}
                    className={cn(
                      "inline-flex min-h-[44px] items-center gap-1.5 rounded-full border px-3.5 text-xs font-medium transition-colors",
                      selected
                        ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                        : "border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-secondary)] hover:border-[var(--border-strong)]"
                    )}
                  >
                    {selected && <Check className="h-3.5 w-3.5" />}
                    <span>{resolveCategoryLabel(cat.slug, lang, categories)}</span>
                  </button>
                );
              })}
            </div>
          </div>

          {/* Report Misread Trigger — strictly Sandbox showcase only (hidden in everyday flow) */}
          {showTelemetry && (
            <div className="border-t border-[var(--border-hairline)] pt-3.5">
              <Button
                type="button"
                variant="outline"
                data-testid="open-parse-error-btn"
                className="w-full justify-between rounded-[12px]"
                onClick={() => {
                  onOpenChange(false);
                  onOpenParseError(transaction);
                }}
              >
                <span className="inline-flex items-center gap-2 text-xs font-medium">
                  <ShieldAlert className="h-4 w-4 text-[var(--fg-secondary)]" />
                  {pick("Báo lỗi đọc nhầm", "Report a misread")}
                </span>
                <span className="text-[11px] text-[var(--fg-muted)]">
                  {pick("Tự động che thông tin cá nhân", "Privacy-safe")}
                </span>
              </Button>
            </div>
          )}
        </div>
      </DrawerContent>
    </Drawer>
  );
}
