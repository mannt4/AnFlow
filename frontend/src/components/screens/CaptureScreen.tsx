"use client";

import React, { useRef, useState } from "react";
import {
  ArrowLeftRight,
  Camera,
  Check,
  FileSpreadsheet,
  Images,
  Mic,
  Send,
  Sparkles,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { confirmHitlItem, ingestMultimodal, ingestStatement } from "@/lib/api";
import {
  convertCurrencyDisplay,
  formatCategoryName,
  formatChannelTag,
  formatMoney,
} from "@/lib/format";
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

function buildSamplePayPayScreenshotBlob(): Blob {
  // Valid minimal PNG header + ANFLOW_MOCK_JSON marker so Sandbox demo works offline in 1 tap
  const nowIso = new Date().toISOString();
  const payload = {
    source_channel: "batch_screenshot",
    is_financial_document: true,
    extraction_notes: "paypay_batch_demo_sample",
    items: [
      {
        tx_type: "expense",
        amount: "890",
        currency: "JPY",
        occurred_at: nowIso,
        merchant: "LAWSON SHIBUYA CENTER",
        category_hint: "convenience_store",
        confidence: 0.94,
      },
      {
        tx_type: "expense",
        amount: "1450",
        currency: "JPY",
        occurred_at: nowIso,
        merchant: "YAYOIKEN MEGURO",
        category_hint: "food_dining",
        confidence: 0.92,
      },
      {
        tx_type: "expense",
        amount: "2150",
        currency: "JPY",
        occurred_at: nowIso,
        merchant: "TOKYU HANDS SHIBUYA",
        category_hint: "shopping",
        confidence: 0.72,
      },
    ],
  };
  const header = new Uint8Array([137, 80, 78, 71, 13, 10, 26, 10]);
  const marker = new TextEncoder().encode(
    `ANFLOW_MOCK_JSON:${JSON.stringify(payload)}`
  );
  return new Blob([header, marker], { type: "image/png" });
}

export function CaptureScreen({
  token,
  isSandbox,
  baseCurrency,
  jpyToVndRate,
  pendingHitl,
  categories,
  onOpenVoiceSheet,
  onIngestSuccess,
  onHitlConfirmed,
  onToast,
}: CaptureScreenProps) {
  const [quickText, setQuickText] = useState("");
  const [busyLane, setBusyLane] = useState<string | null>(null);
  const [selectedSlugByTx, setSelectedSlugByTx] = useState<Record<string, string>>({});
  const [transferModeByTx, setTransferModeByTx] = useState<Record<string, boolean>>({});
  const [confirmingId, setConfirmingId] = useState<string | null>(null);

  const batchInputRef = useRef<HTMLInputElement | null>(null);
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
      onIngestSuccess(res, "QUICK TEXT");
    } catch (err) {
      onToast(
        err instanceof Error ? err.message.toUpperCase() : "CAPTURE FAILED",
        "warn"
      );
    } finally {
      setBusyLane(null);
    }
  };

  const handleFileUpload = async (
    channel: "batch_screenshot" | "receipt_photo" | "csv_pdf",
    file: File | undefined
  ) => {
    if (!file) return;
    setBusyLane(channel);
    try {
      const res =
        channel === "csv_pdf"
          ? await ingestStatement(token, file)
          : await ingestMultimodal(token, {
              channel,
              file,
              filename: file.name,
              source_hint: channel === "batch_screenshot" ? "PayPay/PASMO/VCB" : undefined,
            });
      onIngestSuccess(
        res,
        channel === "batch_screenshot"
          ? "BATCH SCREENSHOT"
          : channel === "receipt_photo"
            ? "RECEIPT OCR"
            : "STATEMENT IMPORT"
      );
    } catch (err) {
      onToast(
        err instanceof Error ? err.message.toUpperCase() : "UPLOAD FAILED",
        "warn"
      );
    } finally {
      setBusyLane(null);
    }
  };

  const handleDemoBatchScreenshot = async () => {
    setBusyLane("batch_screenshot");
    try {
      const blob = buildSamplePayPayScreenshotBlob();
      const res = await ingestMultimodal(token, {
        channel: "batch_screenshot",
        file: blob,
        filename: "paypay-history-demo.png",
        source_hint: "PayPay",
      });
      onIngestSuccess(res, "PAYPAY BATCH");
    } catch (err) {
      onToast(
        err instanceof Error ? err.message.toUpperCase() : "BATCH DEMO FAILED",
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
        err instanceof Error ? err.message.toUpperCase() : "CONFIRM FAILED",
        "warn"
      );
    } finally {
      setConfirmingId(null);
    }
  };

  const categoryMap = new Map(categories.map((c) => [c.slug, c]));

  return (
    <div className="space-y-6">
      {/* Hidden native file inputs */}
      <input
        ref={batchInputRef}
        type="file"
        accept="image/*"
        className="hidden"
        onChange={(e) => {
          void handleFileUpload("batch_screenshot", e.target.files?.[0]);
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
          void handleFileUpload("receipt_photo", e.target.files?.[0]);
          e.target.value = "";
        }}
      />
      <input
        ref={statementInputRef}
        type="file"
        accept=".csv,.pdf,text/csv,application/pdf"
        className="hidden"
        onChange={(e) => {
          void handleFileUpload("csv_pdf", e.target.files?.[0]);
          e.target.value = "";
        }}
      />

      {/* 1. THUMB-ZONE QUICK CAPTURE PAD */}
      <section aria-label="Quick Capture" className="space-y-3">
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-mono uppercase tracking-[0.12em] text-[var(--fg-primary)]">
            QUICK CAPTURE
          </h2>
          <span className="micro-label">ZERO-FRICTION · 5 LANES</span>
        </div>

        {/* Two Primary Large Tactile Cards */}
        <div className="grid grid-cols-2 gap-3">
          {/* Primary Card 1: Batch History Screenshot */}
          <div className="flex flex-col justify-between rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-4">
            <button
              type="button"
              disabled={busyLane !== null}
              onClick={() => batchInputRef.current?.click()}
              className="flex flex-col items-start gap-2.5 text-left"
            >
              <div className="flex h-10 w-10 items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-elevated)]">
                <Images className="h-5 w-5 text-[var(--fg-primary)]" />
              </div>
              <div>
                <p className="text-sm font-semibold leading-snug text-[var(--fg-primary)]">
                  Batch Screenshot
                </p>
                <p className="mt-0.5 font-mono text-[10px] leading-relaxed text-[var(--fg-muted)]">
                  PayPay · PASMO · Suica · VCB · MoMo (8–15 rows)
                </p>
              </div>
            </button>
            {isSandbox && (
              <button
                type="button"
                disabled={busyLane !== null}
                onClick={() => void handleDemoBatchScreenshot()}
                data-testid="demo-batch-screenshot-btn"
                className="mt-3 inline-flex min-h-[44px] items-center justify-center gap-1.5 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-3 font-mono text-[10px] uppercase tracking-[0.1em] text-[var(--fg-secondary)] hover:border-[var(--border-strong)] hover:text-[var(--fg-primary)]"
              >
                <Sparkles className="h-3 w-3 text-[var(--accent-safe)]" />
                {busyLane === "batch_screenshot" ? "PARSING..." : "TRY SAMPLE"}
              </button>
            )}
          </div>

          {/* Primary Card 2: Hold-to-Talk 3s Voice */}
          <button
            type="button"
            disabled={busyLane !== null}
            onClick={onOpenVoiceSheet}
            data-testid="open-voice-capture-btn"
            className="flex flex-col items-start justify-between rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-4 text-left transition-colors hover:border-[var(--border-strong)] active:bg-[var(--bg-elevated)]"
          >
            <div className="flex w-full items-center justify-between">
              <div className="flex h-10 w-10 items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-elevated)]">
                <Mic className="h-5 w-5 text-[var(--fg-primary)]" />
              </div>
              <span className="inline-flex items-center gap-1.5 rounded-full border border-[var(--border-hairline)] px-2 py-0.5 font-mono text-[10px] text-[var(--fg-secondary)]">
                <span className="h-2 w-2 rounded-full bg-[var(--accent-signal)] animate-signal-dot" />
                00:03
              </span>
            </div>
            <div className="mt-2.5">
              <p className="text-sm font-semibold leading-snug text-[var(--fg-primary)]">
                Hold-to-Talk Voice
              </p>
              <p className="mt-0.5 font-mono text-[10px] leading-relaxed text-[var(--fg-muted)]">
                VN · JP · EN mixed · Native audio split
              </p>
            </div>
          </button>
        </div>

        {/* Compact Secondary Strip: Receipt Photo + CSV/PDF Statement */}
        <div className="grid grid-cols-2 gap-3">
          <Button
            type="button"
            variant="outline"
            disabled={busyLane !== null}
            onClick={() => receiptInputRef.current?.click()}
            className="justify-start rounded-[14px] px-3.5 font-mono text-[11px] uppercase tracking-[0.08em]"
          >
            <Camera className="h-4 w-4 shrink-0 text-[var(--fg-secondary)]" />
            <span className="truncate">
              {busyLane === "receipt_photo" ? "PARSING..." : "Receipt Photo"}
            </span>
          </Button>
          <Button
            type="button"
            variant="outline"
            disabled={busyLane !== null}
            onClick={() => statementInputRef.current?.click()}
            className="justify-start rounded-[14px] px-3.5 font-mono text-[11px] uppercase tracking-[0.08em]"
          >
            <FileSpreadsheet className="h-4 w-4 shrink-0 text-[var(--fg-secondary)]" />
            <span className="truncate">
              {busyLane === "csv_pdf" ? "IMPORTING..." : "CSV / PDF Bank"}
            </span>
          </Button>
        </div>

        {/* Inline Quick-Text Bar */}
        <form
          onSubmit={handleQuickTextSubmit}
          className="flex items-center gap-2 rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-1.5 pl-3.5 focus-within:border-[var(--fg-primary)]"
        >
          <Input
            value={quickText}
            onChange={(e) => setQuickText(e.target.value)}
            placeholder="ramen 1100y, gửi mẹ 5tr"
            data-testid="quick-text-input"
            className="min-h-[44px] border-0 bg-transparent px-0 py-0 text-sm focus-visible:border-0"
          />
          <Button
            type="submit"
            size="sm"
            disabled={busyLane !== null || !quickText.trim()}
            data-testid="quick-text-submit"
            className="shrink-0 font-mono text-[11px] uppercase tracking-[0.1em]"
          >
            <Send className="h-3.5 w-3.5" />
            {busyLane === "quick_text" ? "..." : "Log"}
          </Button>
        </form>
      </section>

      {/* 2. ACTIONABLE RECEIPT / TRANSACTION CARDS (HITL REVIEW QUEUE) */}
      <section aria-label="Needs Review Queue" className="space-y-3">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <h2 className="text-sm font-mono uppercase tracking-[0.12em] text-[var(--fg-primary)]">
              NEEDS REVIEW · HITL
            </h2>
            {pendingHitl.length > 0 && (
              <Badge variant="warn">{pendingHitl.length} PENDING</Badge>
            )}
          </div>
          <span className="micro-label">1-TAP PGVECTOR LEARN</span>
        </div>

        {pendingHitl.length === 0 ? (
          <div className="rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-5 py-8 text-center">
            <div className="mx-auto mb-2.5 flex h-9 w-9 items-center justify-center rounded-full bg-[var(--accent-safe-soft)] text-[var(--accent-safe)]">
              <Check className="h-4 w-4" />
            </div>
            <p className="font-mono text-xs uppercase tracking-[0.12em] text-[var(--fg-primary)]">
              INBOX CLEAR · 0 ITEMS PENDING
            </p>
            <p className="mt-1 text-xs text-[var(--fg-secondary)]">
              Every confirmation trains your private pgvector memory for $0 future
              categorization.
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
              const extractionTier = String(
                item.metadata_json?.extraction_tier ?? "llm"
              );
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
                  {/* Card Meta Row */}
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge variant="default">
                        {formatChannelTag(item.source_channel)}
                      </Badge>
                      <Badge
                        variant={extractionTier === "template" ? "safe" : "outline"}
                      >
                        {extractionTier === "template"
                          ? "TIER 1 · $0"
                          : "MULTIMODAL"}
                      </Badge>
                    </div>
                    <Badge variant="warn">
                      {Math.round(item.confidence_score * 100)}% CONF
                    </Badge>
                  </div>

                  {/* Merchant & Multi-Currency Amount */}
                  <div className="flex items-start justify-between gap-3">
                    <div className="min-w-0">
                      <p className="text-[15px] font-semibold leading-snug text-[var(--fg-primary)]">
                        {item.merchant_normalized || item.merchant_raw_sanitized}
                      </p>
                      <p className="mt-0.5 font-mono text-[11px] text-[var(--fg-muted)]">
                        {new Date(item.occurred_at).toLocaleDateString("en-US", {
                          month: "short",
                          day: "numeric",
                        })}{" "}
                        · {item.currency_original}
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

                  {/* 1-Tap Category Pills + Transfer Toggle */}
                  <div className="flex flex-wrap gap-2">
                    {pillSlugs.map((slug) => {
                      const cat = categoryMap.get(slug);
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
                          {cat?.name_en ?? formatCategoryName(slug)}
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
                      Transfer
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
                      className="w-full sm:w-auto font-mono text-[11px] uppercase tracking-[0.12em]"
                    >
                      <Check className="h-3.5 w-3.5" />
                      {confirmingId === item.id
                        ? "UPDATING MEMORY..."
                        : "Confirm & Teach"}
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
