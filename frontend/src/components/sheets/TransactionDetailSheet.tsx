"use client";

import React, { useState } from "react";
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
import { updateTransaction } from "@/lib/api";
import {
  convertCurrencyDisplay,
  formatCategoryName,
  formatChannelTag,
  formatMoney,
} from "@/lib/format";
import type { CategoryItem, TransactionItem } from "@/lib/types";
import { cn } from "@/lib/utils";

interface TransactionDetailSheetProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  token: string;
  transaction: TransactionItem | null;
  categories: CategoryItem[];
  baseCurrency: string;
  jpyToVndRate: number;
  onUpdated: (tx: TransactionItem) => void;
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
  onUpdated,
  onOpenParseError,
}: TransactionDetailSheetProps) {
  const [savingCatId, setSavingCatId] = useState<string | null>(null);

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

  return (
    <Drawer open={open} onOpenChange={onOpenChange}>
      <DrawerContent>
        <DrawerHeader>
          <div className="flex flex-wrap items-center gap-1.5">
            <Badge variant="default">
              {formatChannelTag(transaction.source_channel)}
            </Badge>
            <Badge variant={extractionTier === "template" ? "safe" : "outline"}>
              {extractionTier === "template" ? "TIER 1 · $0" : "MULTIMODAL LLM"}
            </Badge>
            {mergedCount >= 2 && (
              <Badge variant="outline">
                <Layers className="h-3 w-3" />
                {mergedCount} MERGED
              </Badge>
            )}
            {transaction.tx_type === "transfer" && transaction.transfer_group_id && (
              <Badge variant="outline">
                <ArrowLeftRight className="h-3 w-3" />
                TRANSFER LINKED
              </Badge>
            )}
          </div>
          <DrawerTitle className="mt-1 text-lg">
            {transaction.merchant_normalized || transaction.merchant_raw_sanitized}
          </DrawerTitle>
          <DrawerDescription className="font-mono text-xs">
            {new Date(transaction.occurred_at).toLocaleString("en-US", {
              dateStyle: "medium",
              timeStyle: "short",
            })}
          </DrawerDescription>
        </DrawerHeader>

        <div className="space-y-5">
          {/* Amount readout */}
          <div className="rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-4">
            <span className="micro-label block">RECORDED AMOUNT</span>
            <div className="mt-1 flex items-baseline justify-between gap-2">
              <span className="money-num text-3xl font-semibold text-[var(--fg-primary)]">
                {transaction.tx_type === "income" ? "+" : ""}
                {formatMoney(transaction.amount_original, transaction.currency_original)}
              </span>
              {showConverted && (
                <span className="money-num text-xs text-[var(--fg-muted)]">
                  ≈ {formatMoney(convertedVal, baseCurrency)}
                </span>
              )}
            </div>
            <div className="mt-3 grid grid-cols-3 gap-2 border-t border-[var(--border-hairline)] pt-2.5">
              <div>
                <p className="micro-label">TYPE</p>
                <p className="mt-0.5 font-mono text-xs uppercase text-[var(--fg-primary)]">
                  {transaction.tx_type}
                </p>
              </div>
              <div>
                <p className="micro-label">CONFIDENCE</p>
                <p className="mt-0.5 font-mono text-xs tabular-nums text-[var(--fg-primary)]">
                  {Math.round(transaction.confidence_score * 100)}%
                </p>
              </div>
              <div>
                <p className="micro-label">STATUS</p>
                <p className="mt-0.5 font-mono text-xs uppercase text-[var(--fg-primary)]">
                  {transaction.status === "auto_confirmed" ? "CONFIRMED" : "REVIEW"}
                </p>
              </div>
            </div>
          </div>

          {/* 1-tap category update */}
          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <span className="micro-label">CATEGORY</span>
              <span className="font-mono text-[11px] text-[var(--fg-secondary)]">
                {formatCategoryName(transaction.category_slug)}
              </span>
            </div>
            <div className="flex flex-wrap gap-2">
              {editableCategories.slice(0, 10).map((cat) => {
                const selected = cat.id === transaction.category_id;
                return (
                  <button
                    key={cat.id}
                    type="button"
                    disabled={savingCatId !== null}
                    onClick={() => handleCategoryChange(cat)}
                    className={cn(
                      "inline-flex min-h-[44px] items-center gap-1.5 rounded-full border px-3.5 text-xs font-medium transition-colors",
                      selected
                        ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                        : "border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-secondary)] hover:border-[var(--border-strong)]"
                    )}
                  >
                    {selected && <Check className="h-3.5 w-3.5" />}
                    <span>{cat.name_en}</span>
                  </button>
                );
              })}
            </div>
          </div>

          {/* Opt-in Parse-Error Report trigger */}
          <div className="border-t border-[var(--border-hairline)] pt-4">
            <Button
              type="button"
              variant="outline"
              className="w-full justify-between rounded-[12px]"
              onClick={() => {
                onOpenChange(false);
                onOpenParseError(transaction);
              }}
            >
              <span className="inline-flex items-center gap-2 text-xs font-medium">
                <ShieldAlert className="h-4 w-4 text-[var(--fg-secondary)]" />
                Report Parse Error (Redacted Preview)
              </span>
              <span className="font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--fg-muted)]">
                OPT-IN
              </span>
            </Button>
          </div>
        </div>
      </DrawerContent>
    </Drawer>
  );
}
