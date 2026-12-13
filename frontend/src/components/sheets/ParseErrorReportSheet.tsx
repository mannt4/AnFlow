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
import { formatMoney } from "@/lib/format";
import type { ParseErrorReportResponse, TransactionItem } from "@/lib/types";
import { cn } from "@/lib/utils";

const ERROR_CATEGORIES = [
  { key: "wrong_amount", label: "Wrong Amount" },
  { key: "wrong_currency", label: "Wrong Currency" },
  { key: "wrong_merchant", label: "Wrong Merchant" },
  { key: "wrong_date", label: "Wrong Date" },
  { key: "wrong_type", label: "Wrong Type" },
  { key: "duplicate_missed", label: "Duplicate Missed" },
] as const;

type ErrorCategoryKey = (typeof ERROR_CATEGORIES)[number]["key"];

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

  useEffect(() => {
    if (!open || !transaction) return;
    const preset =
      typeof transaction.metadata_json?.redacted_preview === "string"
        ? transaction.metadata_json.redacted_preview
        : `Channel: ${transaction.source_channel} · Merchant: ${transaction.merchant_raw_sanitized} · Parsed: ${formatMoney(transaction.amount_original, transaction.currency_original)} (${transaction.tx_type})`;
    setRawInput(preset);
    setRedactedSnippet(preset);
    setRedactionTypes([]);
    setRedactionsCount(0);
    setExpectedNote("");
    setConfirmed(false);
    setError(null);
  }, [open, transaction]);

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
        setError("Raw email headers or HTML detected. Remove headers before submitting.");
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to scrub preview");
    } finally {
      setPreviewLoading(false);
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!transaction) return;
    if (!confirmed) {
      setError("Please review and confirm the redacted payload before submitting.");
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
      setError(err instanceof Error ? err.message : "Could not submit report");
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
            <span className="micro-label">OPT-IN EVAL FLYWHEEL · ZERO RAW EMAILS</span>
          </div>
          <DrawerTitle>Report Parse Error (Redacted Preview)</DrawerTitle>
          <DrawerDescription>
            Only the PII-scrubbed snippet below is sent to improve parser accuracy.
            Raw emails, cards, phones, and addresses are strictly rejected by the server.
          </DrawerDescription>
        </DrawerHeader>

        <form onSubmit={handleSubmit} className="space-y-4">
          {/* Error category chips */}
          <div className="space-y-2">
            <span className="micro-label block">WHAT WAS MISPARSED?</span>
            <div className="flex flex-wrap gap-2">
              {ERROR_CATEGORIES.map((cat) => (
                <button
                  key={cat.key}
                  type="button"
                  onClick={() => setErrorCategory(cat.key)}
                  className={cn(
                    "min-h-[44px] rounded-full border px-3.5 font-mono text-[11px] uppercase tracking-[0.08em] transition-colors",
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
              <label htmlFor="parse-error-raw" className="micro-label">
                SNIPPET TO SCRUB
              </label>
              <button
                type="button"
                onClick={handleRunRedactionPreview}
                disabled={previewLoading}
                className="font-mono text-[11px] uppercase tracking-[0.1em] text-[var(--accent-safe)] underline-offset-4 hover:underline"
              >
                {previewLoading ? "SCRUBBING..." : "RUN LOCAL PII SCRUB"}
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
              <span className="micro-label">EXACT REDACTED PAYLOAD TO SEND</span>
              <Badge variant="safe">
                {redactionsCount > 0
                  ? `${redactionsCount} PII SCRUBBED`
                  : "REDACTED PREVIEW"}
              </Badge>
            </div>
            <pre className="whitespace-pre-wrap break-words font-mono text-xs leading-relaxed text-[var(--fg-primary)]">
              {redactedSnippet}
            </pre>
            {redactionTypes.length > 0 && (
              <p className="font-mono text-[10px] uppercase tracking-[0.1em] text-[var(--fg-muted)]">
                MASKED TYPES: {redactionTypes.join(", ")}
              </p>
            )}
          </div>

          <div className="space-y-1.5">
            <label htmlFor="expected-note" className="micro-label">
              EXPECTED VALUE (OPTIONAL, NO PII)
            </label>
            <Input
              id="expected-note"
              value={expectedNote}
              onChange={(e) => setExpectedNote(e.target.value)}
              placeholder="e.g. Should be ¥680 JPY, not ¥68"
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
              I inspected the redacted preview above and confirm it contains{" "}
              <strong className="font-medium text-[var(--fg-primary)]">
                no raw email headers or personal PII
              </strong>
              .
            </span>
          </label>

          {error && (
            <div className="flex items-start gap-2 rounded-[10px] border border-[var(--accent-warn)]/40 bg-[var(--accent-warn-soft)] p-3 text-xs text-[var(--accent-warn)]">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
              <span className="font-mono">{error}</span>
            </div>
          )}

          <div className="flex items-center gap-2.5 pt-1">
            <Button
              type="button"
              variant="outline"
              className="flex-1"
              onClick={() => onOpenChange(false)}
            >
              Cancel
            </Button>
            <Button
              type="submit"
              className="flex-1"
              disabled={submitting || !confirmed || !redactedSnippet.trim()}
            >
              <Send className="h-4 w-4" />
              {submitting ? "Submitting..." : "Submit Redacted"}
            </Button>
          </div>
        </form>
      </DrawerContent>
    </Drawer>
  );
}
