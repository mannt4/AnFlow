"use client";

import React from "react";
import { formatCategoryName, formatMoney } from "@/lib/format";
import type { AgentCitation } from "@/lib/types";

interface GroundedTableCardProps {
  columns: string[];
  rows: Array<Record<string, unknown>>;
  citations: AgentCitation[];
  baseCurrency: string;
}

function formatCell(col: string, val: unknown, row: Record<string, unknown>, baseCcy: string): string {
  if (val === null || val === undefined) return "—";
  const lower = col.toLowerCase();
  if (lower === "category_slug") return formatCategoryName(String(val));
  if (lower.includes("share_pct")) return `${val}%`;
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
    lower === "current_balance"
  ) {
    const rowCcy = String(row.currency ?? row.currency_original ?? baseCcy);
    return formatMoney(String(val), rowCcy);
  }
  return String(val);
}

export function GroundedTableCard({
  columns,
  rows,
  citations,
  baseCurrency,
}: GroundedTableCardProps) {
  if (columns.length === 0 || rows.length === 0) return null;

  return (
    <div
      data-testid="genui-grounded-table"
      className="rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] overflow-hidden"
    >
      <div className="flex items-center justify-between border-b border-[var(--border-hairline)] px-3.5 py-2">
        <span className="micro-label">GROUNDED DATA TABLE</span>
        <span className="font-mono text-[10px] text-[var(--fg-muted)]">
          {rows.length} ROW{rows.length !== 1 ? "S" : ""}
        </span>
      </div>

      {/* Horizontally scrollable inside card -> zero page overflow on 390px mobile */}
      <div className="w-full overflow-x-auto">
        <table className="w-full border-collapse text-left font-mono text-[11px]">
          <thead>
            <tr className="border-b border-[var(--border-hairline)] bg-[var(--bg-subtle)]/50">
              {columns.map((col) => (
                <th
                  key={col}
                  className="whitespace-nowrap px-3 py-2 font-medium uppercase tracking-[0.08em] text-[var(--fg-muted)]"
                >
                  {col.replace(/_/g, " ")}
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-[var(--border-hairline)] bg-[var(--bg-surface)]">
            {rows.slice(0, 12).map((row, rIdx) => (
              <tr key={rIdx}>
                {columns.map((col) => (
                  <td
                    key={col}
                    className="whitespace-nowrap px-3 py-2 tabular-nums text-[var(--fg-primary)]"
                  >
                    {formatCell(col, row[col], row, baseCurrency)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {citations.length > 0 && (
        <div className="flex flex-wrap gap-1.5 border-t border-[var(--border-hairline)] px-3.5 py-2.5">
          {citations.slice(0, 4).map((c, idx) => (
            <span
              key={`${c.label}-${idx}`}
              className="inline-flex max-w-full items-center gap-1 rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-2.5 py-1 font-mono text-[10px] text-[var(--fg-secondary)]"
            >
              <span className="shrink-0 text-[var(--fg-muted)]">{c.label}:</span>
              <span
                className={
                  c.currency
                    ? "money-num text-[var(--fg-primary)]"
                    : "truncate font-mono tabular-nums text-[var(--fg-primary)]"
                }
              >
                {c.currency ? formatMoney(c.value, c.currency) : c.value}
              </span>
            </span>
          ))}
        </div>
      )}
    </div>
  );
}
