"use client";

import React, { useState } from "react";
import { ChevronDown, ChevronUp } from "lucide-react";
import { formatMoney } from "@/lib/format";
import {
  type Lang,
  localizeAccountType,
  localizeCadence,
  resolveCategoryLabel,
  useI18n,
} from "@/lib/i18n";
import type { CategoryItem, TableColumnMeta } from "@/lib/types";

interface GroundedTableCardProps {
  columns: string[];
  rows: Array<Record<string, unknown>>;
  schema?: TableColumnMeta[];
  baseCurrency: string;
  timezone?: string;
  categories?: CategoryItem[];
}

const DEFAULT_VISIBLE_ROWS = 8;

const HIDDEN_ID_COLUMNS = new Set([
  "id",
  "user_id",
  "account_id",
  "category_id",
  "transfer_group_id",
  "primary_tx_id",
  "tx_id",
  "transaction_id",
]);

const WEEKDAY_VI: Record<string, string> = {
  monday: "Thứ 2",
  tuesday: "Thứ 3",
  wednesday: "Thứ 4",
  thursday: "Thứ 5",
  friday: "Thứ 6",
  saturday: "Thứ 7",
  sunday: "Chủ nhật",
  mon: "Thứ 2",
  tue: "Thứ 3",
  wed: "Thứ 4",
  thu: "Thứ 5",
  fri: "Thứ 6",
  sat: "Thứ 7",
  sun: "Chủ nhật",
  weekday: "Ngày thường",
  weekdays: "Ngày thường",
  weekend: "Cuối tuần",
  weekends: "Cuối tuần",
  inflow: "Tiền vào",
  outflow: "Tiền ra",
};

const HOUR_BLOCK_VI: Record<string, string> = {
  "Morning (05:00-10:59)": "Sáng (05:00–10:59)",
  "Lunch (11:00-14:59)": "Trưa (11:00–14:59)",
  "Afternoon (15:00-17:59)": "Chiều (15:00–17:59)",
  "Evening (18:00-22:59)": "Tối (18:00–22:59)",
  "Late Night (23:00-04:59)": "Đêm (23:00–04:59)",
};

function formatCompactDate(raw: string, tz: string, includeTime: boolean): string {
  const trimmed = raw.trim();
  if (/^\d{4}-\d{2}-\d{2}$/.test(trimmed)) {
    const [, mm, dd] = trimmed.split("-");
    return `${dd}/${mm}`;
  }
  const parsed = new Date(trimmed);
  if (Number.isNaN(parsed.getTime())) {
    return trimmed;
  }
  try {
    const parts = new Intl.DateTimeFormat("en-GB", {
      timeZone: tz || "Asia/Tokyo",
      day: "2-digit",
      month: "2-digit",
      ...(includeTime ? { hour: "2-digit", minute: "2-digit", hour12: false } : {}),
    }).formatToParts(parsed);
    const map: Record<string, string> = {};
    for (const p of parts) {
      map[p.type] = p.value;
    }
    const base = `${map.day ?? ""}/${map.month ?? ""}`;
    if (includeTime && map.hour && map.minute) {
      return `${base} ${map.hour}:${map.minute}`;
    }
    return base || trimmed;
  } catch {
    return trimmed.slice(0, includeTime ? 16 : 10);
  }
}

function buildFallbackColumnMeta(col: string, baseCurrency: string): TableColumnMeta {
  const low = col.toLowerCase();
  if (low === "category_slug" || low === "category") {
    return { key: col, label_vi: "Danh mục", label_en: "Category", kind: "category" };
  }
  if (low === "tx_type") {
    return { key: col, label_vi: "Loại GD", label_en: "Type", kind: "tx_type" };
  }
  if (low.includes("pct") || low.includes("share")) {
    return { key: col, label_vi: "Tỷ trọng", label_en: "Share", kind: "percent" };
  }
  if (low.includes("count") || low === "days" || low === "days_in_range") {
    return { key: col, label_vi: "Số GD", label_en: "Count", kind: "count" };
  }
  if (low === "occurred_at" || low === "created_at") {
    return { key: col, label_vi: "Thời gian", label_en: "Time", kind: "datetime" };
  }
  if (low === "occurred_date" || low === "date" || low.endsWith("_date")) {
    return { key: col, label_vi: "Ngày", label_en: "Date", kind: "date" };
  }
  if (
    low.includes("amount") ||
    low.includes("total") ||
    low.includes("balance") ||
    low.includes("spent") ||
    low.includes("net")
  ) {
    return {
      key: col,
      label_vi: "Số tiền",
      label_en: "Amount",
      kind: "money",
      currency: baseCurrency,
    };
  }
  return {
    key: col,
    label_vi: col.replace(/_/g, " "),
    label_en: col.replace(/_/g, " "),
    kind: "text",
  };
}

function formatTypedCell(
  colMeta: TableColumnMeta,
  val: unknown,
  row: Record<string, unknown>,
  baseCcy: string,
  tz: string,
  lang: Lang,
  categories?: CategoryItem[]
): string {
  if (val === null || val === undefined || val === "") return "—";
  const strVal = String(val);
  const lowKey = colMeta.key.toLowerCase();

  if (colMeta.kind === "category") {
    return resolveCategoryLabel(strVal, lang, categories);
  }
  if (colMeta.kind === "tx_type") {
    const ttMap: Record<string, { vi: string; en: string }> = {
      expense: { vi: "Chi tiêu", en: "Expense" },
      income: { vi: "Thu nhập", en: "Income" },
      transfer: { vi: "Chuyển khoản", en: "Transfer" },
      refund: { vi: "Hoàn tiền / P2P nhận", en: "Refund / P2P In" },
      adjustment: { vi: "Điều chỉnh", en: "Adjustment" },
    };
    const found = ttMap[strVal.toLowerCase()];
    return found ? found[lang] : strVal;
  }
  if (colMeta.kind === "percent") {
    const n = Number.parseFloat(strVal.replace("%", ""));
    if (!Number.isFinite(n)) return strVal;
    const formatted = n.toFixed(1).replace(/\.0$/, "");
    return `${formatted}%`;
  }
  if (colMeta.kind === "count") {
    const n = Number.parseFloat(strVal.replace(/,/g, ""));
    return Number.isFinite(n) ? Math.round(n).toLocaleString("en-US") : strVal;
  }
  if (colMeta.kind === "money") {
    // Already preformatted string with currency symbol -> return directly
    if (/^[+-]?[¥￥₫$€£]/.test(strVal.trim())) {
      return strVal;
    }
    const rowCcy = String(
      colMeta.currency ?? row.currency ?? row.currency_original ?? baseCcy
    );
    return formatMoney(strVal, rowCcy);
  }
  if (colMeta.kind === "date") {
    return formatCompactDate(strVal, tz, false);
  }
  if (colMeta.kind === "datetime") {
    return formatCompactDate(strVal, tz, true);
  }

  // Domain-friendly text normalizations
  if (lowKey === "account_type") {
    return localizeAccountType(strVal, lang);
  }
  if (lowKey === "cadence") {
    return localizeCadence(strVal, lang);
  }
  if (lang === "vi") {
    const wd = WEEKDAY_VI[strVal.trim().toLowerCase()];
    if (wd) return wd;
    const hb = HOUR_BLOCK_VI[strVal.trim()];
    if (hb) return hb;
  }
  if (lowKey === "label") {
    return resolveCategoryLabel(strVal, lang, categories);
  }
  return strVal;
}

export function GroundedTableCard({
  columns,
  rows,
  schema,
  baseCurrency,
  timezone = "Asia/Tokyo",
  categories,
}: GroundedTableCardProps) {
  const { lang, pick } = useI18n();
  const [expanded, setExpanded] = useState(false);

  if (rows.length === 0) return null;

  const resolvedCols: TableColumnMeta[] =
    schema && schema.length > 0
      ? schema.filter((c) => !HIDDEN_ID_COLUMNS.has(c.key.toLowerCase()))
      : columns
          .filter((c) => !HIDDEN_ID_COLUMNS.has(c.toLowerCase()))
          .map((c) => buildFallbackColumnMeta(c, baseCurrency));

  if (resolvedCols.length === 0) return null;

  const hasMore = rows.length > DEFAULT_VISIBLE_ROWS;
  const visibleRows = expanded ? rows : rows.slice(0, DEFAULT_VISIBLE_ROWS);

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
          {pick(
            `${rows.length} dòng`,
            `${rows.length} row${rows.length !== 1 ? "s" : ""}`
          )}
        </span>
      </div>

      {/* Horizontally scrollable inside card -> zero clipping & zero page overflow on 390px mobile */}
      <div className="w-full overflow-x-auto">
        <table className="w-full border-collapse text-left text-[11px]">
          <thead>
            <tr className="border-b border-[var(--border-hairline)] bg-[var(--bg-subtle)]/50">
              {resolvedCols.map((col, cIdx) => {
                const isNum =
                  col.kind === "money" ||
                  col.kind === "percent" ||
                  col.kind === "count";
                return (
                  <th
                    key={col.key}
                    className={`whitespace-nowrap px-2.5 py-2 text-[10px] font-semibold uppercase tracking-[0.06em] text-[var(--fg-muted)] ${
                      isNum ? "text-right" : "text-left"
                    } ${
                      cIdx === 0
                        ? "sticky left-0 z-10 bg-[var(--bg-elevated)]"
                        : ""
                    }`}
                  >
                    {lang === "vi" ? col.label_vi : col.label_en}
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody className="divide-y divide-[var(--border-hairline)] bg-[var(--bg-surface)]">
            {visibleRows.map((row, rIdx) => (
              <tr key={rIdx}>
                {resolvedCols.map((col, cIdx) => {
                  const isNum =
                    col.kind === "money" ||
                    col.kind === "percent" ||
                    col.kind === "count";
                  const cellText = formatTypedCell(
                    col,
                    row[col.key],
                    row,
                    baseCurrency,
                    timezone,
                    lang,
                    categories
                  );
                  return (
                    <td
                      key={col.key}
                      title={cellText.length > 28 ? cellText : undefined}
                      className={`whitespace-nowrap px-2.5 py-2 text-[var(--fg-primary)] ${
                        isNum
                          ? "money-num text-right font-medium tabular-nums"
                          : "font-sans text-left max-w-[180px] truncate"
                      } ${
                        cIdx === 0
                          ? "sticky left-0 bg-[var(--bg-surface)] font-medium"
                          : ""
                      }`}
                    >
                      {cellText}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {hasMore && (
        <button
          type="button"
          onClick={() => setExpanded((prev) => !prev)}
          data-testid="grounded-table-expand-btn"
          className="flex min-h-[38px] w-full items-center justify-center gap-1.5 border-t border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-3 text-[11px] font-medium text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
        >
          {expanded ? (
            <>
              <ChevronUp className="h-3.5 w-3.5" />
              {pick("Thu gọn", "Show less")}
            </>
          ) : (
            <>
              <ChevronDown className="h-3.5 w-3.5" />
              {pick(
                `Xem tất cả ${rows.length} dòng`,
                `Show all ${rows.length} rows`
              )}
            </>
          )}
        </button>
      )}
    </div>
  );
}
