"use client";

import React, { useEffect, useState } from "react";
import { ShieldCheck, AlertTriangle, Send } from "lucide-react";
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
import { previewRedaction, reportParseError } from "@/lib/api";
import { formatChannelTag, formatMoney } from "@/lib/format";
import { useI18n } from "@/lib/i18n";
import type { ParseErrorReportResponse, TransactionItem } from "@/lib/types";
import { cn } from "@/lib/utils";

type ErrorCategoryKey =
  | "wrong_amount"
  | "wrong_currency"
  | "wrong_merchant"
  | "wrong_date"
  | "wrong_type"
  | "duplicate_missed";

interface ParseErrorReportSheetProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  token: string;
  transaction: TransactionItem | null;
  onReported: (res: ParseErrorReportResponse) => void;
}

export function ParseErrorReportSheet({
  open,
  onOpenChange,
  token,
  transaction,
  onReported,
}: ParseErrorReportSheetProps) {
  const { lang, pick } = useI18n();
  const [errorCategory, setErrorCategory] = useState<ErrorCategoryKey>("wrong_amount");
  const [rawInput, setRawInput] = useState("");
  const [redactedSnippet, setRedactedSnippet] = useState("");
  const [redactionTypes, setRedactionTypes] = useState<string[]>([]);
  const [redactionsCount, setRedactionsCount] = useState(0);
  const [expectedNote, setExpectedNote] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const errorCategories: Array<{ key: ErrorCategoryKey; label: string }> = [
    { key: "wrong_amount", label: pick("Sai số tiền", "Wrong amount") },
    { key: "wrong_currency", label: pick("Sai loại tiền", "Wrong currency") },
    { key: "wrong_merchant", label: pick("Sai tên nơi chi", "Wrong merchant") },
    { key: "wrong_date", label: pick("Sai ngày giờ", "Wrong date") },
    { key: "wrong_type", label: pick("Sai thu / chi", "Wrong type") },
    { key: "duplicate_missed", label: pick("Bị trùng giao dịch", "Duplicate missed") },
  ];

  useEffect(() => {
    if (!open || !transaction) return;
    const preset =
      typeof transaction.metadata_json?.redacted_preview === "string"
        ? transaction.metadata_json.redacted_preview
        : `${formatChannelTag(transaction.source_channel, lang)} · ${transaction.merchant_raw_sanitized} · ${formatMoney(transaction.amount_original, transaction.currency_original)}`;
    setRawInput(preset);
    setRedactedSnippet(preset);
    setRedactionTypes([]);
    setRedactionsCount(0);
    setExpectedNote("");
    setConfirmed(false);
    setError(null);
  }, [open, transaction, lang]);

  const handleRunRedactionPreview = async () => {
    if (!rawInput.trim()) return;
    setPreviewLoading(true);
    setError(null);
    try {
      const res = await previewRedaction(token, rawInput);
      setRedactedSnippet(res.redacted_snippet);
      setRedactionTypes(res.redaction_types);
      setRedactionsCount(res.redactions_count);
      if (!res.safe_to_submit) {
        setError(
          pick(
            "Nội dung vẫn còn phần tiêu đề email hoặc mã HTML. Hãy xóa bớt trước khi gửi nhé.",
            "Raw email headers or HTML detected. Please trim them before sending."
          )
        );
      }
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : pick("Không thể che thông tin lúc này.", "Could not scrub preview right now.")
      );
    } finally {
      setPreviewLoading(false);
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!transaction) return;
    if (!confirmed) {
      setError(
        pick(
          "Vui lòng xem lại đoạn nội dung đã che và tích xác nhận trước khi gửi.",
          "Please review the redacted preview and check the confirmation box before sending."
        )
      );
      return;
    }

    setSubmitting(true);
    setError(null);
    try {
      const res = await reportParseError(token, {
        transaction_id: transaction.id,
        source_channel: transaction.source_channel,
        error_category: errorCategory,
        redacted_snippet: redactedSnippet.trim(),
        expected_note: expectedNote.trim() || undefined,
        user_confirmed_redacted: true,
      });
      onReported(res);
      onOpenChange(false);
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : pick("Không thể gửi báo lỗi.", "Could not submit report.")
      );
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Drawer open={open} onOpenChange={onOpenChange}>
      <DrawerContent>
        <DrawerHeader>
          <div className="flex items-center gap-2">
            <ShieldCheck className="h-4 w-4 text-[var(--accent-safe)]" />
            <span className="micro-label">
              {pick("BẢO VỆ RIÊNG TƯ", "PRIVACY-PROTECTED")}
            </span>
          </div>
          <DrawerTitle>{pick("Báo lỗi đọc nhầm", "Report a misread")}</DrawerTitle>
          <DrawerDescription>
            {pick(
              "Thông tin cá nhân như số tài khoản, số điện thoại sẽ tự động bị che trước khi gửi. Chúng tôi chỉ nhận đoạn mẫu ngắn để cải thiện độ chính xác.",
              "Personal details like account numbers, card numbers, and phone numbers are automatically hidden before sending."
            )}
          </DrawerDescription>
        </DrawerHeader>

        <form onSubmit={handleSubmit} className="space-y-4">
          {/* Error category chips */}
          <div className="space-y-2">
            <span className="block text-xs font-medium text-[var(--fg-secondary)]">
              {pick("AnFlow đã đọc nhầm phần nào?", "What was misread?")}
            </span>
            <div className="flex flex-wrap gap-2">
              {errorCategories.map((cat) => (
                <button
                  key={cat.key}
                  type="button"
                  onClick={() => setErrorCategory(cat.key)}
                  className={cn(
                    "min-h-[44px] rounded-full border px-3.5 text-xs font-medium transition-colors",
                    errorCategory === cat.key
                      ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                      : "border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-secondary)] hover:border-[var(--border-strong)]"
                  )}
                >
                  {cat.label}
                </button>
              ))}
            </div>
          </div>

          {/* Editable snippet + live scrub button */}
          <div className="space-y-2">
            <div className="flex items-center justify-between gap-2">
              <label
                htmlFor="parse-error-raw"
                className="text-xs font-medium text-[var(--fg-secondary)]"
              >
                {pick("Đoạn văn bản mẫu", "Sample snippet")}
              </label>
              <button
                type="button"
                onClick={() => void handleRunRedactionPreview()}
                disabled={previewLoading}
                className="text-xs font-semibold text-[var(--accent-safe)] underline-offset-4 hover:underline"
              >
                {previewLoading
                  ? pick("Đang che thông tin...", "Hiding details...")
                  : pick("Che thông tin cá nhân", "Hide personal info")}
              </button>
            </div>
            <textarea
              id="parse-error-raw"
              rows={3}
              value={rawInput}
              onChange={(e) => {
                setRawInput(e.target.value);
                setRedactedSnippet(e.target.value);
              }}
              className="w-full rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-3 font-mono text-xs text-[var(--fg-primary)] focus:border-[var(--fg-primary)] focus:outline-none"
            />
          </div>

          {/* Exact Redacted Payload Preview */}
          <div className="rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3.5 space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-xs font-medium text-[var(--fg-secondary)]">
                {pick("Nội dung sẽ được gửi đi", "Preview of what will be sent")}
              </span>
              <Badge variant="safe">
                {redactionsCount > 0
                  ? pick(`Đã che ${redactionsCount} mục`, `${redactionsCount} hidden`)
                  : pick("Xem trước", "Preview")}
              </Badge>
            </div>
            <pre className="whitespace-pre-wrap break-words font-mono text-xs leading-relaxed text-[var(--fg-primary)]">
              {redactedSnippet}
            </pre>
            {redactionTypes.length > 0 && (
              <p className="text-[11px] text-[var(--fg-muted)]">
                {pick("Đã ẩn:", "Masked:")} {redactionTypes.join(", ")}
              </p>
            )}
          </div>

          <div className="space-y-1.5">
            <label
              htmlFor="expected-note"
              className="block text-xs font-medium text-[var(--fg-secondary)]"
            >
              {pick("Kết quả đúng nên là gì? (không bắt buộc)", "What should it be? (optional)")}
            </label>
            <Input
              id="expected-note"
              value={expectedNote}
              onChange={(e) => setExpectedNote(e.target.value)}
              placeholder={pick(
                "VD: Đúng ra là ¥680 chứ không phải ¥68",
                "e.g. Should be ¥680 JPY, not ¥68"
              )}
            />
          </div>

          {/* Mandatory explicit opt-in checkbox */}
          <label className="flex min-h-[44px] cursor-pointer items-start gap-3 rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-3">
            <input
              type="checkbox"
              checked={confirmed}
              onChange={(e) => setConfirmed(e.target.checked)}
              className="mt-0.5 h-4 w-4 accent-[var(--fg-primary)]"
            />
            <span className="text-xs leading-relaxed text-[var(--fg-secondary)]">
              {pick(
                "Mình đã kiểm tra đoạn xem trước ở trên và xác nhận không còn thông tin cá nhân nhạy cảm.",
                "I reviewed the preview above and confirm it contains no sensitive personal details."
              )}
            </span>
          </label>

          {error && (
            <div className="flex items-start gap-2 rounded-[10px] border border-[var(--accent-warn)]/40 bg-[var(--accent-warn-soft)] p-3 text-xs text-[var(--accent-warn)]">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
              <span>{error}</span>
            </div>
          )}

          <div className="flex items-center gap-2.5 pt-1">
            <Button
              type="button"
              variant="outline"
              className="flex-1"
              onClick={() => onOpenChange(false)}
            >
              {pick("Đóng", "Cancel")}
            </Button>
            <Button
              type="submit"
              className="flex-1"
              disabled={submitting || !confirmed || !redactedSnippet.trim()}
            >
              <Send className="h-4 w-4" />
              {submitting
                ? pick("Đang gửi...", "Sending...")
                : pick("Gửi báo lỗi", "Send report")}
            </Button>
          </div>
        </form>
      </DrawerContent>
    </Drawer>
  );
}
