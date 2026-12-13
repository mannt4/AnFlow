"use client";

import React from "react";
import { Badge } from "@/components/ui/badge";
import { formatMoney, toNumeric } from "@/lib/format";

interface SafeToSpendBlockProps {
  data: Record<string, unknown>;
  baseCurrency: string;
}

export function SafeToSpendBlock({ data, baseCurrency }: SafeToSpendBlockProps) {
  const ccy = String(data.base_currency || baseCurrency || "JPY");
  const daily = toNumeric(data.safe_to_spend_daily as string | number);
  const weekly = toNumeric(data.safe_to_spend_weekly as string | number);
  const total = toNumeric(data.safe_to_spend_total as string | number);
  const liquid = toNumeric(data.liquid_balance_base as string | number);
  const upcoming = toNumeric(data.upcoming_obligations_base as string | number);
  const savings = toNumeric(data.monthly_savings_target_base as string | number);
  const daysRem = Number(data.days_remaining ?? 0);
  const isTight = total <= 0;

  return (
    <div
      data-testid="genui-safe-to-spend"
      className="rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3.5 space-y-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <span
            className={`h-2 w-2 rounded-full ${
              isTight ? "bg-[var(--accent-warn)]" : "bg-[var(--accent-safe)]"
            }`}
          />
          <span className="micro-label">SAFE TO SPEND · {daysRem}D REMAINING</span>
        </div>
        <Badge variant={isTight ? "warn" : "safe"}>
          {isTight ? "TIGHT · ADJUST PLAN" : "DETERMINISTIC DECIMAL"}
        </Badge>
      </div>

      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div>
          <p className="money-num text-2xl font-semibold text-[var(--fg-primary)]">
            {formatMoney(daily, ccy)}
            <span className="ml-1 text-xs font-normal text-[var(--fg-muted)]">/ DAY</span>
          </p>
        </div>
        <div className="text-right font-mono text-xs text-[var(--fg-secondary)]">
          <span className="money-num">{formatMoney(weekly, ccy)} / WK</span>
          <span className="mx-1.5 text-[var(--border-strong)]">·</span>
          <span className="money-num">{formatMoney(total, ccy)} TOTAL</span>
        </div>
      </div>

      <div className="grid grid-cols-3 gap-2 border-t border-[var(--border-hairline)] pt-2.5">
        <div className="min-w-0">
          <p className="micro-label truncate">LIQUID</p>
          <p className="money-num mt-0.5 text-xs font-medium text-[var(--fg-primary)]">
            {formatMoney(liquid, ccy, { compact: true })}
          </p>
        </div>
        <div className="min-w-0">
          <p className="micro-label truncate">UPCOMING</p>
          <p className="money-num mt-0.5 text-xs font-medium text-[var(--fg-secondary)]">
            {formatMoney(upcoming, ccy, { compact: true })}
          </p>
        </div>
        <div className="min-w-0">
          <p className="micro-label truncate">SAVINGS</p>
          <p className="money-num mt-0.5 text-xs font-medium text-[var(--fg-secondary)]">
            {formatMoney(savings, ccy, { compact: true })}
          </p>
        </div>
      </div>
    </div>
  );
}
