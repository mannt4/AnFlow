"use client";

import React, { useRef, useState } from "react";
import {
  ArrowLeftRight,
  Camera,
  Check,
  FileSpreadsheet,
  Mic,
  Send,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { confirmHitlItem, ingestMultimodal, ingestStatement } from "@/lib/api";
import {
  convertCurrencyDisplay,
  formatChannelTag,
  formatMoney,
  formatShortDate,
} from "@/lib/format";
import { resolveCategoryLabel, useI18n } from "@/lib/i18n";
import type {
  CategoryItem,
  HITLFeedbackResult,
  IngestResult,
  PendingHITLItem,
} from "@/lib/types";
import { cn } from "@/lib/utils";

interface CaptureScreenProps {
  token: string;
  isSandbox: boolean;
  userTimezone: string;
  baseCurrency: string;
  jpyToVndRate: number;
  pendingHitl: PendingHITLItem[];
  categories: CategoryItem[];
  onOpenVoiceSheet: () => void;
  onIngestSuccess: (result: IngestResult, label: string) => void;
  onHitlConfirmed: (txId: string, res: HITLFeedbackResult) => void;
  onToast: (text: string, tone?: "safe" | "neutral" | "warn") => void;
}

const DEFAULT_SUGGESTIONS = ["food_dining", "shopping", "other_expense"];

export function CaptureScreen({
  token,
  userTimezone,
  baseCurrency,
  jpyToVndRate,
  pendingHitl,
  categories,
  onOpenVoiceSheet,
  onIngestSuccess,
  onHitlConfirmed,
  onToast,
}: CaptureScreenProps) {
  const { lang, pick } = useI18n();
  const [quickText, setQuickText] = useState("");
  const [busyLane, setBusyLane] = useState<string | null>(null);
  const [selectedSlugByTx, setSelectedSlugByTx] = useState<Record<string, string>>({});
  const [transferModeByTx, setTransferModeByTx] = useState<Record<string, boolean>>({});
  const [confirmingId, setConfirmingId] = useState<string | null>(null);

  const receiptInputRef = useRef<HTMLInputElement | null>(null);
  const statementInputRef = useRef<HTMLInputElement | null>(null);

  const handleQuickTextSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const val = quickText.trim();
    if (!val) return;
    setBusyLane("quick_text");
    try {
      const res = await ingestMultimodal(token, {
        channel: "quick_text",
        text: val,
      });
      setQuickText("");
      onIngestSuccess(res, pick("Ghi nhanh", "Quick note"));
    } catch (err) {
      onToast(
        err instanceof Error
          ? err.message
          : pick("Không thể ghi giao dịch", "Could not log expense"),
        "warn"
      );
    } finally {
      setBusyLane(null);
    }
  };

  const handleFileUpload = async (
    channel: "receipt_photo" | "csv_pdf",
    file: File | undefined
  ) => {
    if (!file) return;
    if (channel === "receipt_photo" && file.size > 15 * 1024 * 1024) {
      onToast(
        pick("Ảnh vượt quá giới hạn 15MB.", "Image exceeds the 15MB limit."),
        "warn"
      );
      return;
    }
    setBusyLane(channel);
    try {
      const res =
        channel === "csv_pdf"
          ? await ingestStatement(token, file)
          : await ingestMultimodal(token, {
              channel: "receipt_photo",
              file,
              filename: file.name,
            });
      onIngestSuccess(
        res,
        channel === "receipt_photo"
          ? pick("Hóa đơn / Chuyển khoản", "Receipt / Transfer")
          : pick("Sao kê CSV / PDF", "CSV / PDF statement")
      );
    } catch (err) {
      onToast(
        err instanceof Error
          ? err.message
          : pick("Tải tệp lên thất bại", "Upload failed"),
        "warn"
      );
    } finally {
      setBusyLane(null);
    }
  };

  const handleConfirmHitl = async (item: PendingHITLItem) => {
    setConfirmingId(item.id);
    const isTransfer = Boolean(transferModeByTx[item.id]);
    const chosenSlug =
      selectedSlugByTx[item.id] ?? item.category_slug ?? DEFAULT_SUGGESTIONS[0];

    try {
      const res = await confirmHitlItem(token, item.id, {
        category_slug: isTransfer ? "internal_transfer" : chosenSlug,
        tx_type: isTransfer ? "transfer" : item.tx_type,
      });
      onHitlConfirmed(item.id, res);
    } catch (err) {
      onToast(
        err instanceof Error
          ? err.message
          : pick("Xác nhận thất bại", "Confirmation failed"),
        "warn"
      );
    } finally {
      setConfirmingId(null);
    }
  };

  return (
    <div className="space-y-6">
      {/* Hidden native file inputs */}
      <input
        ref={statementInputRef}
        type="file"
        accept=".csv,.pdf,text/csv,application/pdf"
        data-testid="capture-statement-input"
        className="hidden"
        onChange={(e) => {
          void handleFileUpload("csv_pdf", e.target.files?.[0]);
          e.target.value = "";
        }}
      />
      <input
        ref={receiptInputRef}
        type="file"
        accept="image/*"
        capture="environment"
        data-testid="capture-receipt-input"
        className="hidden"
        onChange={(e) => {
          void handleFileUpload("receipt_photo", e.target.files?.[0]);
          e.target.value = "";
        }}
      />

      {/* 1. THUMB-ZONE QUICK CAPTURE PAD */}
      <section aria-label={pick("Ghi nhanh", "Quick Capture")} className="space-y-3">
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-xs font-mono font-semibold uppercase tracking-[0.12em] text-[var(--fg-primary)]">
            {pick("GHI NHANH & SAO KÊ", "CAPTURE & STATEMENTS")}
          </h2>
          <span className="shrink-0 text-[11px] text-[var(--fg-muted)]">
            {pick("Chính xác cao · JPY & VND", "High-precision · JPY & VND")}
          </span>
        </div>

        {/* Two Primary Large Tactile Cards: (1) CSV/PDF Statement, (2) Single Receipt/Transfer */}
        <div className="grid grid-cols-2 gap-3">
          {/* Primary Card 1: CSV / PDF Statement */}
          <button
            type="button"
            disabled={busyLane !== null}
            onClick={() => statementInputRef.current?.click()}
            data-testid="capture-statement-card"
            className="flex flex-col items-start justify-between rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-4 text-left transition-colors hover:border-[var(--border-strong)] active:bg-[var(--bg-elevated)] disabled:opacity-50"
          >
            <div className="flex h-10 w-10 items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-elevated)]">
              <FileSpreadsheet className="h-5 w-5 text-[var(--fg-primary)]" />
            </div>
            <div className="mt-2.5">
              <p className="text-sm font-semibold leading-snug text-[var(--fg-primary)]">
                {busyLane === "csv_pdf"
                  ? pick("Đang nhập sao kê...", "Importing...")
                  : pick("Sao kê CSV / PDF", "CSV / PDF Statement")}
              </p>
              <p className="mt-1 text-[11px] leading-relaxed text-[var(--fg-muted)]">
                {pick(
                  "PayPay · MUFG · SMBC · Rakuten · Sao kê ngân hàng",
                  "PayPay · MUFG · SMBC · Rakuten · Bank CSV or PDF"
                )}
              </p>
            </div>
          </button>

          {/* Primary Card 2: Single Receipt / Transfer Photo (1 image = 1 tx) */}
          <button
            type="button"
            disabled={busyLane !== null}
            onClick={() => receiptInputRef.current?.click()}
            data-testid="capture-receipt-card"
            className="flex flex-col items-start justify-between rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-4 text-left transition-colors hover:border-[var(--border-strong)] active:bg-[var(--bg-elevated)] disabled:opacity-50"
          >
            <div className="flex w-full items-center justify-between">
              <div className="flex h-10 w-10 items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-elevated)]">
                <Camera className="h-5 w-5 text-[var(--fg-primary)]" />
              </div>
              <span className="rounded-full border border-[var(--border-hairline)] px-2 py-0.5 font-mono text-[10px] text-[var(--fg-secondary)]">
                1:1
              </span>
            </div>
            <div className="mt-2.5">
              <p className="text-sm font-semibold leading-snug text-[var(--fg-primary)]">
                {busyLane === "receipt_photo"
                  ? pick("Đang đọc hóa đơn...", "Reading receipt...")
                  : pick("Hóa đơn / Chuyển khoản", "Receipt / Transfer")}
              </p>
              <p className="mt-1 text-[11px] leading-relaxed text-[var(--fg-muted)]">
                {pick(
                  "Chụp hoặc chọn 1 ảnh = 1 giao dịch · Bill Nhật, PayPay, VietQR",
                  "1 photo = 1 transaction · JP receipts, PayPay, VietQR"
                )}
              </p>
            </div>
          </button>
        </div>

        {/* Quick-Capture Strip: Text + 3s Voice */}
        <div className="space-y-2">
          <div className="flex items-center justify-between gap-2">
            <span className="text-[11px] font-medium text-[var(--fg-secondary)]">
              {pick("Ghi nhanh (Nhắn hoặc Nói 3 giây)", "Quick Log (Type or 3s Voice)")}
            </span>
          </div>

          <form
            onSubmit={handleQuickTextSubmit}
            className="flex items-center gap-1.5 rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-1.5 pl-3.5 focus-within:border-[var(--fg-primary)]"
          >
            <Input
              value={quickText}
              onChange={(e) => setQuickText(e.target.value)}
              placeholder={pick(
                "ramen 1.100 yên, 7-eleven 680y, gửi mẹ 5tr",
                "ramen 1100y, 7-eleven 680y, sent mom 5tr"
              )}
              data-testid="quick-text-input"
              className="min-h-[44px] border-0 bg-transparent px-0 py-0 text-sm focus-visible:border-0"
            />
            <button
              type="button"
              disabled={busyLane !== null}
              onClick={onOpenVoiceSheet}
              data-testid="open-voice-capture-btn"
              aria-label={pick("Ghi bằng giọng nói 3 giây", "Record 3s voice note")}
              className="inline-flex min-h-[44px] min-w-[44px] shrink-0 items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-elevated)] text-[var(--fg-primary)] transition-colors hover:border-[var(--border-strong)]"
            >
              <Mic className="h-4 w-4" />
            </button>
            <Button
              type="submit"
              size="sm"
              disabled={busyLane !== null || !quickText.trim()}
              data-testid="quick-text-submit"
              className="shrink-0 text-xs font-semibold"
            >
              <Send className="h-3.5 w-3.5" />
              {busyLane === "quick_text" ? "..." : pick("Ghi", "Log")}
            </Button>
          </form>
        </div>
      </section>

      {/* 2. ACTIONABLE REVIEW QUEUE (Beginner-Friendly, Zero Engineering Jargon) */}
      <section aria-label={pick("Cần bạn xác nhận", "Needs confirmation")} className="space-y-3">
        <div className="space-y-1">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-xs font-mono font-semibold uppercase tracking-[0.12em] text-[var(--fg-primary)]">
              {pick("CẦN BẠN XÁC NHẬN", "NEEDS CONFIRMATION")}
            </h2>
            {pendingHitl.length > 0 && (
              <Badge variant="warn" className="shrink-0">
                {pick(`${pendingHitl.length} mục`, `${pendingHitl.length} pending`)}
              </Badge>
            )}
          </div>
          <p className="text-xs text-[var(--fg-secondary)]">
            {pick(
              "Chọn đúng mục chi — lần sau AnFlow tự nhớ giúp bạn",
              "Pick the right category — AnFlow will remember next time"
            )}
          </p>
        </div>

        {pendingHitl.length === 0 ? (
          <div className="rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-5 py-8 text-center">
            <div className="mx-auto mb-2.5 flex h-9 w-9 items-center justify-center rounded-full bg-[var(--accent-safe-soft)] text-[var(--accent-safe)]">
              <Check className="h-4 w-4" />
            </div>
            <p className="text-sm font-semibold text-[var(--fg-primary)]">
              {pick("Đã xác nhận hết · 0 mục chờ", "All caught up · 0 pending")}
            </p>
            <p className="mt-1 text-xs text-[var(--fg-secondary)]">
              {pick(
                "Mỗi lần bạn xác nhận, AnFlow sẽ tự nhớ để phân loại chính xác hơn lần sau.",
                "Every confirmation teaches AnFlow how you categorize your spending automatically."
              )}
            </p>
          </div>
        ) : (
          <div className="space-y-3">
            {pendingHitl.map((item) => {
              const rawSuggested = Array.isArray(
                item.metadata_json?.suggested_categories
              )
                ? (item.metadata_json.suggested_categories as string[])
                : [];
              const pillSlugs = Array.from(
                new Set(
                  [
                    ...(rawSuggested.length > 0 ? rawSuggested : DEFAULT_SUGGESTIONS),
                    item.category_slug || "other_expense",
                  ].filter(Boolean)
                )
              ).slice(0, 3);

              const activeSlug =
                selectedSlugByTx[item.id] ?? item.category_slug ?? pillSlugs[0];
              const isTransfer = Boolean(transferModeByTx[item.id]);
              const showConverted =
                item.currency_original.toUpperCase() !== baseCurrency.toUpperCase();
              const converted = showConverted
                ? convertCurrencyDisplay(
                    item.amount_original,
                    item.currency_original,
                    baseCurrency,
                    jpyToVndRate
                  )
                : 0;

              return (
                <article
                  key={item.id}
                  data-testid="hitl-action-card"
                  className="rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-4 space-y-3.5"
                >
                  {/* Clean Meta Row (No TIER 1 / MULTIMODAL / 62% CONF clutter) */}
                  <div className="flex items-center justify-between gap-2">
                    <Badge variant="default">
                      {formatChannelTag(item.source_channel, lang)}
                    </Badge>
                    <span className="font-mono text-[11px] text-[var(--fg-muted)]">
                      {formatShortDate(item.occurred_at, userTimezone, lang)} ·{" "}
                      {item.currency_original}
                    </span>
                  </div>

                  {/* Merchant & Multi-Currency Amount */}
                  <div className="flex items-start justify-between gap-3">
                    <div className="min-w-0">
                      <p className="text-[15px] font-semibold leading-snug text-[var(--fg-primary)]">
                        {item.merchant_normalized || item.merchant_raw_sanitized}
                      </p>
                    </div>
                    <div className="shrink-0 text-right">
                      <p className="money-num text-lg font-semibold text-[var(--fg-primary)]">
                        {formatMoney(item.amount_original, item.currency_original)}
                      </p>
                      {showConverted && (
                        <p className="money-num text-xs text-[var(--fg-muted)]">
                          ≈ {formatMoney(converted, baseCurrency)}
                        </p>
                      )}
                    </div>
                  </div>

                  {/* 1-Tap Localized Category Pills + Transfer Toggle */}
                  <div className="flex flex-wrap gap-2">
                    {pillSlugs.map((slug) => {
                      const isSelected = !isTransfer && activeSlug === slug;
                      return (
                        <button
                          key={slug}
                          type="button"
                          onClick={() => {
                            setTransferModeByTx((prev) => ({
                              ...prev,
                              [item.id]: false,
                            }));
                            setSelectedSlugByTx((prev) => ({
                              ...prev,
                              [item.id]: slug,
                            }));
                          }}
                          className={cn(
                            "min-h-[44px] rounded-full border px-3.5 text-xs font-medium transition-colors",
                            isSelected
                              ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                              : "border-[var(--border-hairline)] bg-[var(--bg-elevated)] text-[var(--fg-secondary)] hover:border-[var(--border-strong)]"
                          )}
                        >
                          {resolveCategoryLabel(slug, lang, categories)}
                        </button>
                      );
                    })}

                    <button
                      type="button"
                      onClick={() =>
                        setTransferModeByTx((prev) => ({
                          ...prev,
                          [item.id]: !prev[item.id],
                        }))
                      }
                      className={cn(
                        "inline-flex min-h-[44px] items-center gap-1.5 rounded-full border px-3.5 text-xs font-medium transition-colors",
                        isTransfer
                          ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                          : "border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-secondary)] hover:border-[var(--border-strong)]"
                      )}
                    >
                      <ArrowLeftRight className="h-3.5 w-3.5" />
                      {pick("Chuyển khoản", "Transfer")}
                    </button>
                  </div>

                  {/* Confirm Action */}
                  <div className="flex items-center justify-end border-t border-[var(--border-hairline)] pt-3">
                    <Button
                      type="button"
                      size="sm"
                      disabled={confirmingId === item.id}
                      onClick={() => void handleConfirmHitl(item)}
                      data-testid="hitl-confirm-btn"
                      className="w-full sm:w-auto text-xs font-semibold"
                    >
                      <Check className="h-3.5 w-3.5" />
                      {confirmingId === item.id
                        ? pick("Đang lưu...", "Saving...")
                        : pick("Xác nhận", "Confirm")}
                    </Button>
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
