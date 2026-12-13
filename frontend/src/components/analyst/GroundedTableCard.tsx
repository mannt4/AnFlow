"use client";

import React from "react";
import { formatMoney } from "@/lib/format";
import {
  type Lang,
  localizeAccountType,
  localizeCadence,
  resolveCategoryLabel,
  useI18n,
} from "@/lib/i18n";
import type { CategoryItem } from "@/lib/types";

interface GroundedTableCardProps {
  columns: string[];
  rows: Array<Record<string, unknown>>;
  baseCurrency: string;
  categories?: CategoryItem[];
}

const AMOUNT_COLUMNS = new Set([
  "amount_base",
  "total_base",
  "total_amount_base",
  "balance_base",
  "amount_original",
  "total_original",
  "net_spending",
  "balance_original",
  "current_balance",
  "average_amount_original",
]);

const NUMERIC_COLUMNS = new Set([
  ...AMOUNT_COLUMNS,
  "share_pct",
  "transaction_count",
  "tx_count",
]);

function humanizeColumnHeader(col: string, lang: Lang): string {
  const key = col.toLowerCase();
  const map: Record<string, { vi: string; en: string }> = {
    name: { vi: "Tài khoản", en: "Account" },
    account_type: { vi: "Loại ví", en: "Type" },
    balance_original: { vi: "Số dư", en: "Balance" },
    balance_base: { vi: "Quy đổi", en: "Converted" },
    current_balance: { vi: "Số dư", en: "Balance" },
    currency: { vi: "Tiền tệ", en: "Currency" },
    currency_original: { vi: "Tiền tệ", en: "Currency" },
    label: { vi: "Hạng mục", en: "Item" },
    category_slug: { vi: "Danh mục", en: "Category" },
    merchant: { vi: "Dịch vụ", en: "Service" },
    merchant_raw_sanitized: { vi: "Nơi chi", en: "Merchant" },
    merchant_normalized: { vi: "Nơi chi", en: "Merchant" },
    net_spending: { vi: "Đã chi", en: "Spent" },
    total_original: { vi: "Nguyên tệ", en: "Original" },
    total_base: { vi: "Quy đổi", en: "Total" },
    total_amount_base: { vi: "Tổng chi", en: "Total" },
    amount_original: { vi: "Số tiền", en: "Amount" },
    amount_base: { vi: "Quy đổi", en: "Converted" },
    share_pct: { vi: "Tỷ trọng", en: "Share" },
    transaction_count: { vi: "Số GD", en: "Count" },
    tx_count: { vi: "Số GD", en: "Count" },
    cadence: { vi: "Chu kỳ", en: "Cycle" },
    average_amount_original: { vi: "Mức phí", en: "Amount" },
    predicted_next_due_date: { vi: "Gia hạn", en: "Next due" },
  };
  const found = map[key];
  if (found) return found[lang];
  return col.replace(/_/g, " ");
}

function formatCell(
  col: string,
  val: unknown,
  row: Record<string, unknown>,
  baseCcy: string,
  lang: Lang,
  categories?: CategoryItem[]
): string {
  if (val === null || val === undefined) return "—";
  const lower = col.toLowerCase();

  if (lower === "category_slug") {
    return resolveCategoryLabel(String(val), lang, categories);
  }
  if (lower === "label") {
    return resolveCategoryLabel(String(val), lang, categories);
  }
  if (lower === "account_type") {
    return localizeAccountType(String(val), lang);
  }
  if (lower === "cadence") {
    return localizeCadence(String(val), lang);
  }
  if (lower.includes("share_pct")) {
    const n = Number.parseFloat(String(val));
    return Number.isFinite(n) ? `${n.toFixed(1)}%` : `${val}%`;
  }
  if (
    lower.includes("amount_base") ||
    lower.includes("total_base") ||
    lower === "balance_base"
  ) {
    return formatMoney(String(val), baseCcy);
  }
  if (
    lower.includes("amount_original") ||
    lower === "total_original" ||
    lower === "net_spending" ||
    lower === "balance_original" ||
    lower === "current_balance" ||
    lower === "average_amount_original"
  ) {
    const rowCcy = String(row.currency ?? row.currency_original ?? baseCcy);
    return formatMoney(String(val), rowCcy);
  }
  return String(val);
}

export function GroundedTableCard({
  columns,
  rows,
  baseCurrency,
  categories,
}: GroundedTableCardProps) {
  const { lang, pick } = useI18n();
  if (columns.length === 0 || rows.length === 0) return null;

  // Omit redundant `currency` column when currency symbols (¥, ₫, $) are already formatted in amount cells
  const hasFormattedAmountCol = columns.some((c) => AMOUNT_COLUMNS.has(c.toLowerCase()));
  const displayColumns = hasFormattedAmountCol
    ? columns.filter((c) => c.toLowerCase() !== "currency")
    : columns;

  return (
    <div
      data-testid="genui-grounded-table"
      className="rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] overflow-hidden"
    >
      <div className="flex items-center justify-between border-b border-[var(--border-hairline)] px-3.5 py-2">
        <span className="micro-label">
          {pick("BẢNG CHI TIẾT", "DETAIL TABLE")}
        </span>
        <span className="font-mono text-[10px] text-[var(--fg-muted)]">
          {pick(`${rows.length} dòng`, `${rows.length} row${rows.length !== 1 ? "s" : ""}`)}
        </span>
      </div>

      {/* Horizontally scrollable inside card -> zero clipping & zero page overflow on 390px mobile */}
      <div className="w-full overflow-x-auto">
        <table className="w-full border-collapse text-left text-[11px]">
          <thead>
            <tr className="border-b border-[var(--border-hairline)] bg-[var(--bg-subtle)]/50">
              {displayColumns.map((col) => {
                const isNum = NUMERIC_COLUMNS.has(col.toLowerCase());
                return (
                  <th
                    key={col}
                    className={`whitespace-nowrap px-2.5 py-2 text-[10px] font-semibold uppercase tracking-[0.06em] text-[var(--fg-muted)] ${
                      isNum ? "text-right" : "text-left"
                    }`}
                  >
                    {humanizeColumnHeader(col, lang)}
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody className="divide-y divide-[var(--border-hairline)] bg-[var(--bg-surface)]">
            {rows.slice(0, 12).map((row, rIdx) => (
              <tr key={rIdx}>
                {displayColumns.map((col) => {
                  const isNum = NUMERIC_COLUMNS.has(col.toLowerCase());
                  return (
                    <td
                      key={col}
                      className={`whitespace-nowrap px-2.5 py-2 text-[var(--fg-primary)] ${
                        isNum
                          ? "money-num text-right font-medium"
                          : "font-sans text-left"
                      }`}
                    >
                      {formatCell(col, row[col], row, baseCurrency, lang, categories)}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
