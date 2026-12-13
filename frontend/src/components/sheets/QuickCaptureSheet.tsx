"use client";

import React, { useEffect, useRef, useState } from "react";
import { AlertCircle, Camera, FileSpreadsheet, Mic, Send, Upload } from "lucide-react";
import {
  Drawer,
  DrawerContent,
  DrawerDescription,
  DrawerHeader,
  DrawerTitle,
} from "@/components/ui/drawer";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ingestMultimodal, ingestStatement } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
import type { IngestResult } from "@/lib/types";

interface QuickCaptureSheetProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  token: string;
  baseCurrency: string;
  initialFocus?: "screenshot" | "text";
  onCaptured: (result: IngestResult, label: string) => Promise<void> | void;
  onSwitchToVoice: () => void;
}

export function QuickCaptureSheet({
  open,
  onOpenChange,
  token,
  baseCurrency,
  initialFocus = "screenshot",
  onCaptured,
  onSwitchToVoice,
}: QuickCaptureSheetProps) {
  const { pick } = useI18n();
  const [busyLane, setBusyLane] = useState<string | null>(null);
  const [quickText, setQuickText] = useState("");
  const [error, setError] = useState<string | null>(null);

  const receiptInputRef = useRef<HTMLInputElement | null>(null);
  const statementInputRef = useRef<HTMLInputElement | null>(null);
  const textInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (open && initialFocus === "text") {
      const timer = setTimeout(() => {
        textInputRef.current?.focus();
      }, 150);
      return () => clearTimeout(timer);
    }
    return undefined;
  }, [open, initialFocus]);

  const handleFileUpload = async (
    channel: "receipt_photo" | "csv_pdf",
    file: File | undefined
  ) => {
    if (!file) return;
    if (channel === "receipt_photo" && file.size > 15 * 1024 * 1024) {
      setError(
        pick("Ảnh vượt quá giới hạn 15MB.", "Image exceeds the 15MB limit.")
      );
      return;
    }
    setBusyLane(channel);
    setError(null);
    try {
      const res =
        channel === "csv_pdf"
          ? await ingestStatement(token, file)
          : await ingestMultimodal(token, {
              channel: "receipt_photo",
              file,
              filename: file.name,
            });
      await onCaptured(
        res,
        channel === "receipt_photo"
          ? pick("Hóa đơn / Chuyển khoản", "Receipt / Transfer")
          : pick("Sao kê CSV / PDF", "CSV / PDF statement")
      );
      onOpenChange(false);
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : pick("Không thể xử lý tệp lúc này.", "Could not process file.")
      );
    } finally {
      setBusyLane(null);
    }
  };

  const handleQuickTextSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const val = quickText.trim();
    if (!val) return;
    setBusyLane("quick_text");
    setError(null);
    try {
      const res = await ingestMultimodal(token, {
        channel: "quick_text",
        text: val,
      });
      setQuickText("");
      await onCaptured(res, pick("Ghi nhanh", "Quick note"));
      onOpenChange(false);
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : pick("Không thể ghi khoản chi.", "Could not log expense.")
      );
    } finally {
      setBusyLane(null);
    }
  };

  const quickTextForm = (
    <div className="space-y-1.5">
      <label
        htmlFor="sheet-quick-text"
        className="block text-xs font-medium text-[var(--fg-secondary)]"
      >
        {initialFocus === "text"
          ? pick("Nhập nhanh 1 hoặc nhiều khoản chi", "Type one or more expenses")
          : pick("Hoặc gõ nhanh 1 khoản chi", "Or type a quick expense")}
      </label>
      <form
        onSubmit={handleQuickTextSubmit}
        className="flex items-center gap-2 rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-1.5 pl-3.5 focus-within:border-[var(--fg-primary)]"
      >
        <Input
          ref={textInputRef}
          id="sheet-quick-text"
          value={quickText}
          onChange={(e) => setQuickText(e.target.value)}
          placeholder={
            baseCurrency === "VND"
              ? pick("phở bò 55k, cà phê 42k", "pho 55k, coffee 42k")
              : pick("ramen 1100y, 7-eleven 680y", "ramen 1100y, 7-eleven 680y")
          }
          data-testid="sheet-quick-text-input"
          className="min-h-[44px] border-0 bg-transparent px-0 py-0 text-sm focus-visible:border-0"
        />
        <Button
          type="submit"
          size="sm"
          disabled={busyLane !== null || !quickText.trim()}
          data-testid="sheet-quick-text-submit"
          className="shrink-0 text-xs font-semibold"
        >
          <Send className="h-3.5 w-3.5" />
          {busyLane === "quick_text" ? "..." : pick("Ghi", "Log")}
        </Button>
      </form>
    </div>
  );

  return (
    <Drawer open={open} onOpenChange={onOpenChange}>
      <DrawerContent dotMatrix>
        <input
          ref={receiptInputRef}
          type="file"
          accept="image/*"
          capture="environment"
          data-testid="sheet-receipt-input"
          className="hidden"
          onChange={(e) => {
            void handleFileUpload("receipt_photo", e.target.files?.[0]);
            e.target.value = "";
          }}
        />
        <input
          ref={statementInputRef}
          type="file"
          accept=".csv,.pdf,text/csv,application/pdf"
          data-testid="sheet-statement-input"
          className="hidden"
          onChange={(e) => {
            void handleFileUpload("csv_pdf", e.target.files?.[0]);
            e.target.value = "";
          }}
        />

        <DrawerHeader>
          <div className="flex items-center gap-2">
            <span className="h-2 w-2 rounded-full bg-[var(--accent-safe)]" />
            <span className="micro-label">
              {pick("GHI NHANH · 10 GIÂY", "QUICK CAPTURE · 10S")}
            </span>
          </div>
          <DrawerTitle>
            {initialFocus === "text"
              ? pick("Ghi nhanh 1 khoản chi", "Log a quick expense")
              : pick("Chụp hóa đơn hoặc nhập sao kê", "Scan a receipt or import statement")}
          </DrawerTitle>
          <DrawerDescription>
            {initialFocus === "text"
              ? pick(
                  "Gõ tự nhiên như nhắn tin — hỗ trợ cả Yên (¥) và VND (₫) trong cùng một dòng.",
                  "Type naturally like a text message — JPY and VND both work in the same line."
                )
              : pick(
                  "Chọn 1 ảnh hóa đơn / biên lai chuyển khoản đơn lẻ (1 ảnh = 1 giao dịch), hoặc nhập file sao kê CSV / PDF.",
                  "Pick 1 receipt or transfer photo (1 image = 1 transaction), or upload a CSV / PDF bank statement."
                )}
          </DrawerDescription>
        </DrawerHeader>

        <div className="space-y-4" data-testid="quick-capture-sheet-body">
          {initialFocus === "text" && quickTextForm}

          {/* Primary Single Receipt / Transfer Dropzone */}
          <button
            type="button"
            disabled={busyLane !== null}
            onClick={() => receiptInputRef.current?.click()}
            data-testid="quick-capture-pick-receipt"
            className="flex min-h-[112px] w-full flex-col items-center justify-center gap-2 rounded-[16px] border border-dashed border-[var(--border-strong)] bg-[var(--bg-elevated)] px-4 py-4 text-center transition-colors hover:border-[var(--fg-primary)] disabled:opacity-50"
          >
            <div className="flex h-10 w-10 items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)]">
              {busyLane === "receipt_photo" ? (
                <Upload className="h-5 w-5 text-[var(--accent-safe)] animate-pulse" />
              ) : (
                <Camera className="h-5 w-5 text-[var(--fg-primary)]" />
              )}
            </div>
            <div>
              <p className="text-sm font-semibold text-[var(--fg-primary)]">
                {busyLane === "receipt_photo"
                  ? pick("Đang đọc hóa đơn...", "Reading receipt...")
                  : pick("Chụp / chọn 1 ảnh hóa đơn", "Pick 1 Receipt / Transfer Photo")}
              </p>
              <p className="mt-0.5 font-mono text-[10px] uppercase tracking-[0.1em] text-[var(--fg-muted)]">
                1 IMAGE = 1 TX · JP RECEIPT · PAYPAY · VIETQR
              </p>
            </div>
          </button>

          {/* Secondary Quick Lanes: CSV/PDF Statement & 3s Voice */}
          <div className="grid grid-cols-2 gap-2.5">
            <Button
              type="button"
              variant="outline"
              disabled={busyLane !== null}
              onClick={() => statementInputRef.current?.click()}
              className="justify-start rounded-[12px] px-3.5 text-xs font-medium"
            >
              <FileSpreadsheet className="h-4 w-4 shrink-0 text-[var(--fg-secondary)]" />
              <span className="truncate">
                {busyLane === "csv_pdf"
                  ? pick("Đang nhập...", "Importing...")
                  : pick("Sao kê CSV / PDF", "CSV / PDF")}
              </span>
            </Button>

            <Button
              type="button"
              variant="outline"
              disabled={busyLane !== null}
              onClick={() => {
                onOpenChange(false);
                onSwitchToVoice();
              }}
              className="justify-start rounded-[12px] px-3.5 text-xs font-medium"
            >
              <Mic className="h-4 w-4 shrink-0 text-[var(--fg-secondary)]" />
              <span className="truncate">{pick("Nói 3 giây", "3s Voice")}</span>
            </Button>
          </div>

          {initialFocus !== "text" && (
            <div className="border-t border-[var(--border-hairline)] pt-3.5">
              {quickTextForm}
            </div>
          )}

          {error && (
            <div className="flex items-start gap-2 rounded-[12px] border border-[var(--accent-warn)]/35 bg-[var(--accent-warn-soft)] p-3 text-xs text-[var(--accent-warn)]">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
              <span>{error}</span>
            </div>
          )}
        </div>
      </DrawerContent>
    </Drawer>
  );
}
