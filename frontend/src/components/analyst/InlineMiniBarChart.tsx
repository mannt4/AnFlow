"use client";

import React from "react";
import { formatMoney, toNumeric } from "@/lib/format";
import { type Lang, resolveCategoryLabel, useI18n } from "@/lib/i18n";
import type { CategoryItem } from "@/lib/types";

export interface MiniBarItem {
  label: string;
  amount: number;
  currency: string;
  sharePct: number;
  txCount?: number;
}

export function extractMiniBarItems(
  data: Record<string, unknown>,
  tableRows: Array<Record<string, unknown>>,
  baseCurrency: string,
  lang: Lang = "vi",
  categories?: CategoryItem[]
): MiniBarItem[] {
  // Case 1: Typed `get_spending_breakdown` buckets
  if (Array.isArray(data.buckets) && data.buckets.length > 0) {
    const groupBy = String(data.group_by ?? "category");
    return (data.buckets as Array<Record<string, unknown>>)
      .slice(0, 7)
      .map((b) => {
        const rawKey = String(b.key ?? b.label ?? "other_expense");
        const label =
          groupBy === "category"
            ? resolveCategoryLabel(rawKey, lang, categories)
            : String(b.label ?? rawKey);
        return {
          label,
          amount: toNumeric(b.net_spending as string | number),
          currency: String(b.currency ?? baseCurrency),
          sharePct: toNumeric(b.share_pct as string | number),
          txCount: Number(b.transaction_count ?? 0),
        };
      })
      .filter((item) => item.amount > 0);
  }

  // Case 2: Sandboxed SQL summary rows (by currency, category, or merchant)
  if (tableRows.length > 0) {
    const first = tableRows[0];
    const labelKey =
      "currency_original" in first
        ? "currency_original"
        : "category_slug" in first
          ? "category_slug"
          : "merchant_raw_sanitized" in first
            ? "merchant_raw_sanitized"
            : "label" in first
              ? "label"
              : null;

    const valKey =
      "total_base" in first
        ? "total_base"
        : "total_amount_base" in first
          ? "total_amount_base"
          : "net_spending" in first
            ? "net_spending"
            : null;

    if (labelKey && valKey) {
      const rawItems = tableRows
        .slice(0, 7)
        .map((row) => ({
          label:
            labelKey === "category_slug"
              ? resolveCategoryLabel(String(row[labelKey] ?? "other_expense"), lang, categories)
              : String(row[labelKey] ?? (lang === "vi" ? "Khác" : "Other")),
          amount: toNumeric(row[valKey] as string | number),
          currency: baseCurrency,
          txCount: row.tx_count !== undefined ? Number(row.tx_count) : undefined,
        }))
        .filter((i) => i.amount > 0);

      const sum = rawItems.reduce((acc, item) => acc + item.amount, 0);
      if (sum > 0) {
        return rawItems.map((i) => ({
          ...i,
          sharePct: Math.round((i.amount / sum) * 1000) / 10,
        }));
      }
    }
  }

  return [];
}

interface InlineMiniBarChartProps {
  items: MiniBarItem[];
  title?: string;
}

export function InlineMiniBarChart({
  items,
  title,
}: InlineMiniBarChartProps) {
  const { pick } = useI18n();
  if (items.length === 0) return null;

  const maxAmount = Math.max(...items.map((i) => i.amount), 1);
  const heading = title ?? pick("PHÂN BỔ CHI TIÊU", "SPENDING BREAKDOWN");

  return (
    <div
      data-testid="genui-mini-bar-chart"
      className="rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3.5 space-y-3"
    >
      <div className="flex items-center justify-between gap-2">
        <span className="micro-label">{heading}</span>
        <span className="font-mono text-[10px] text-[var(--fg-muted)]">
          {pick(`${items.length} mục`, `${items.length} items`)}
        </span>
      </div>

      <div className="space-y-2.5">
        {items.map((item, idx) => {
          const widthPct = Math.max(4, Math.min(100, (item.amount / maxAmount) * 100));
          return (
            <div key={`${item.label}-${idx}`} className="space-y-1">
              <div className="flex items-baseline justify-between gap-2 text-xs">
                <span className="truncate font-medium text-[var(--fg-primary)]">
                  {item.label}
                  {item.txCount !== undefined && item.txCount > 0 && (
                    <span className="ml-1.5 font-mono text-[10px] text-[var(--fg-muted)]">
                      ({item.txCount})
                    </span>
                  )}
                </span>
                <div className="flex shrink-0 items-baseline gap-2">
                  <span className="money-num font-medium text-[var(--fg-primary)]">
                    {formatMoney(item.amount, item.currency)}
                  </span>
                  <span className="money-num w-11 text-right text-[11px] text-[var(--fg-muted)]">
                    {item.sharePct.toFixed(1)}%
                  </span>
                </div>
              </div>
              <div className="h-1.5 w-full overflow-hidden rounded-full bg-[var(--bg-subtle)]">
                <div
                  style={{ width: `${widthPct}%` }}
                  className={
                    idx === 0
                      ? "h-full rounded-full bg-[var(--accent-safe)]"
                      : "h-full rounded-full bg-[var(--fg-primary)] opacity-75"
                  }
                />
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
