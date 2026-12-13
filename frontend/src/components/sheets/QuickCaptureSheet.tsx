"use client";

import React, { useRef, useState } from "react";
import { AlertCircle, Camera, Images, Mic, Send, Upload } from "lucide-react";
import {
  Drawer,
  DrawerContent,
  DrawerDescription,
  DrawerHeader,
  DrawerTitle,
} from "@/components/ui/drawer";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ingestMultimodal } from "@/lib/api";
import type { IngestResult } from "@/lib/types";

interface QuickCaptureSheetProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  token: string;
  baseCurrency: string;
  onCaptured: (result: IngestResult, label: string) => Promise<void> | void;
  onSwitchToVoice: () => void;
}

export function QuickCaptureSheet({
  open,
  onOpenChange,
  token,
  baseCurrency,
  onCaptured,
  onSwitchToVoice,
}: QuickCaptureSheetProps) {
  const [busyLane, setBusyLane] = useState<string | null>(null);
  const [quickText, setQuickText] = useState("");
  const [error, setError] = useState<string | null>(null);

  const screenshotInputRef = useRef<HTMLInputElement | null>(null);
  const receiptInputRef = useRef<HTMLInputElement | null>(null);

  const handleImageUpload = async (
    channel: "batch_screenshot" | "receipt_photo",
    file: File | undefined
  ) => {
    if (!file) return;
    setBusyLane(channel);
    setError(null);
    try {
      const res = await ingestMultimodal(token, {
        channel,
        file,
        filename: file.name,
        source_hint:
          channel === "batch_screenshot"
            ? baseCurrency === "VND"
              ? "VCB/MoMo"
              : "PayPay/PASMO"
            : undefined,
      });
      await onCaptured(
        res,
        channel === "batch_screenshot" ? "BATCH SCREENSHOT" : "RECEIPT OCR"
      );
      onOpenChange(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Image capture failed");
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
      await onCaptured(res, "QUICK TEXT");
      onOpenChange(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Quick text failed");
    } finally {
      setBusyLane(null);
    }
  };

  return (
    <Drawer open={open} onOpenChange={onOpenChange}>
      <DrawerContent dotMatrix>
        <input
          ref={screenshotInputRef}
          type="file"
          accept="image/*"
          className="hidden"
          onChange={(e) => {
            void handleImageUpload("batch_screenshot", e.target.files?.[0]);
            e.target.value = "";
          }}
        />
        <input
          ref={receiptInputRef}
          type="file"
          accept="image/*"
          capture="environment"
          className="hidden"
          onChange={(e) => {
            void handleImageUpload("receipt_photo", e.target.files?.[0]);
            e.target.value = "";
          }}
        />

        <DrawerHeader>
          <div className="flex items-center gap-2">
            <span className="h-2 w-2 rounded-full bg-[var(--accent-safe)]" />
            <span className="micro-label">QUICK CAPTURE · 10S MOBILE</span>
          </div>
          <DrawerTitle>Drop 1 PayPay / VCB History Screenshot</DrawerTitle>
          <DrawerDescription>
            Upload a single scrolling or standard history screenshot from PayPay,
            PASMO, Suica, VCB, Techcombank, or MoMo to extract 8–15 rows at once.
          </DrawerDescription>
        </DrawerHeader>

        <div className="space-y-4" data-testid="quick-capture-sheet-body">
          {/* Primary Tactile Dropzone / Picker */}
          <button
            type="button"
            disabled={busyLane !== null}
            onClick={() => screenshotInputRef.current?.click()}
            data-testid="quick-capture-pick-screenshot"
            className="flex min-h-[124px] w-full flex-col items-center justify-center gap-2.5 rounded-[16px] border border-dashed border-[var(--border-strong)] bg-[var(--bg-elevated)] px-4 py-5 text-center transition-colors hover:border-[var(--fg-primary)] disabled:opacity-50"
          >
            <div className="flex h-11 w-11 items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)]">
              {busyLane === "batch_screenshot" ? (
                <Upload className="h-5 w-5 text-[var(--accent-safe)] animate-pulse" />
              ) : (
                <Images className="h-5 w-5 text-[var(--fg-primary)]" />
              )}
            </div>
            <div>
              <p className="text-sm font-semibold text-[var(--fg-primary)]">
                {busyLane === "batch_screenshot"
                  ? "Parsing screenshot rows..."
                  : "Choose History Screenshot"}
              </p>
              <p className="mt-0.5 font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--fg-muted)]">
                PAYPAY · PASMO · VCB · MOMO · PNG / JPG
              </p>
            </div>
          </button>

          {/* Secondary Quick Lanes: Receipt Photo & 3s Voice */}
          <div className="grid grid-cols-2 gap-2.5">
            <Button
              type="button"
              variant="outline"
              disabled={busyLane !== null}
              onClick={() => receiptInputRef.current?.click()}
              className="justify-start rounded-[12px] px-3.5 font-mono text-[11px] uppercase tracking-[0.08em]"
            >
              <Camera className="h-4 w-4 shrink-0 text-[var(--fg-secondary)]" />
              <span className="truncate">
                {busyLane === "receipt_photo" ? "PARSING..." : "Receipt"}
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
              className="justify-start rounded-[12px] px-3.5 font-mono text-[11px] uppercase tracking-[0.08em]"
            >
              <Mic className="h-4 w-4 shrink-0 text-[var(--fg-secondary)]" />
              <span className="truncate">3s Voice</span>
            </Button>
          </div>

          {/* Instant Quick-Text Fallback */}
          <div className="space-y-1.5 border-t border-[var(--border-hairline)] pt-3.5">
            <label htmlFor="sheet-quick-text" className="micro-label block">
              OR TYPE 1 QUICK EXPENSE (VN / JP / EN)
            </label>
            <form
              onSubmit={handleQuickTextSubmit}
              className="flex items-center gap-2 rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-1.5 pl-3.5 focus-within:border-[var(--fg-primary)]"
            >
              <Input
                id="sheet-quick-text"
                value={quickText}
                onChange={(e) => setQuickText(e.target.value)}
                placeholder={
                  baseCurrency === "VND"
                    ? "phở bò 55k, grab 42k"
                    : "ramen 1100y, 7-eleven 680y"
                }
                data-testid="sheet-quick-text-input"
                className="min-h-[44px] border-0 bg-transparent px-0 py-0 text-sm focus-visible:border-0"
              />
              <Button
                type="submit"
                size="sm"
                disabled={busyLane !== null || !quickText.trim()}
                data-testid="sheet-quick-text-submit"
                className="shrink-0 font-mono text-[11px] uppercase tracking-[0.1em]"
              >
                <Send className="h-3.5 w-3.5" />
                {busyLane === "quick_text" ? "..." : "Log"}
              </Button>
            </form>
          </div>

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
