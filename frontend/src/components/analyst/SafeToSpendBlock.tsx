"use client";

import React from "react";
import { Badge } from "@/components/ui/badge";
import { formatMoney, toNumeric } from "@/lib/format";
import { useI18n } from "@/lib/i18n";

interface SafeToSpendBlockProps {
  data: Record<string, unknown>;
  baseCurrency: string;
  showTelemetry?: boolean;
}

export function SafeToSpendBlock({
  data,
  baseCurrency,
  showTelemetry = false,
}: SafeToSpendBlockProps) {
  const { pick } = useI18n();
  const ccy = String(data.base_currency || baseCurrency || "JPY");
  const daily = toNumeric(data.safe_to_spend_daily as string | number);
  const weekly = toNumeric(data.safe_to_spend_weekly as string | number);
  const total = toNumeric(data.safe_to_spend_total as string | number);
  const isPaycheck = data.budget_mode === "paycheck_cycle";
  const monthlyInc = toNumeric(data.monthly_income_base as string | number);
  const liquid = toNumeric(data.liquid_balance_base as string | number);
  const upcoming = toNumeric(
    (data.total_cycle_fixed_obligations_base ?? data.upcoming_obligations_base) as string | number
  );
  const savings = toNumeric(data.monthly_savings_target_base as string | number);
  const cycleVar = toNumeric(data.cycle_variable_spent_base as string | number);
  const daysRem = Number(data.days_remaining ?? 0);
  const isTight = total <= 0;

  return (
    <div
      data-testid="genui-safe-to-spend"
      className="rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3.5 space-y-3"
    >
      <div className="flex items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-2">
          <span
            className={`h-2 w-2 shrink-0 rounded-full ${
              isTight ? "bg-[var(--accent-warn)]" : "bg-[var(--accent-safe)]"
            }`}
          />
          <span className="micro-label truncate tracking-[0.08em]">
            {pick(
              `TIÊU AN TOÀN · ${daysRem} NGÀY`,
              `SAFE TO SPEND · ${daysRem}D LEFT`
            )}
          </span>
        </div>
        <Badge variant={isTight ? "warn" : "safe"} className="shrink-0">
          {isTight
            ? pick("Hơi sát", "Tight")
            : showTelemetry
              ? "DETERMINISTIC DECIMAL"
              : pick("Ổn định", "On track")}
        </Badge>
      </div>

      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div>
          <p className="money-num text-2xl font-semibold text-[var(--fg-primary)]">
            {formatMoney(daily, ccy)}
            <span className="ml-1 font-sans text-xs font-normal text-[var(--fg-muted)]">
              {pick("/ ngày", "/ day")}
            </span>
          </p>
        </div>
        <div className="text-right text-xs text-[var(--fg-secondary)]">
          <span className="money-num">
            {formatMoney(weekly, ccy)}
            {pick("/tuần", "/wk")}
          </span>
          <span className="mx-1.5 text-[var(--border-strong)]">·</span>
          <span className="money-num font-medium text-[var(--fg-primary)]">
            {formatMoney(total, ccy)}
          </span>{" "}
          <span className="text-[var(--fg-muted)]">{pick("còn lại", "left")}</span>
        </div>
      </div>

      {isPaycheck ? (
        <div className="grid grid-cols-2 gap-2 border-t border-[var(--border-hairline)] pt-2.5 sm:grid-cols-4">
          <div className="min-w-0">
            <p className="truncate text-[11px] font-medium text-[var(--fg-muted)]">
              {pick("Thu nhập", "Income")}
            </p>
            <p className="money-num mt-0.5 text-xs font-semibold text-[var(--fg-primary)]">
              {formatMoney(monthlyInc, ccy, { compact: true })}
            </p>
          </div>
          <div className="min-w-0">
            <p className="truncate text-[11px] font-medium text-[var(--fg-muted)]">
              {pick("Cố định", "Fixed bills")}
            </p>
            <p className="money-num mt-0.5 text-xs font-medium text-[var(--fg-secondary)]">
              {formatMoney(upcoming, ccy, { compact: true })}
            </p>
          </div>
          <div className="min-w-0">
            <p className="truncate text-[11px] font-medium text-[var(--fg-muted)]">
              {pick("Tiết kiệm", "Savings")}
            </p>
            <p className="money-num mt-0.5 text-xs font-medium text-[var(--fg-secondary)]">
              {formatMoney(savings, ccy, { compact: true })}
            </p>
          </div>
          <div className="min-w-0">
            <p className="truncate text-[11px] font-medium text-[var(--fg-muted)]">
              {pick("Đã chi", "Spent")}
            </p>
            <p className="money-num mt-0.5 text-xs font-medium text-[var(--fg-secondary)]">
              {formatMoney(cycleVar, ccy, { compact: true })}
            </p>
          </div>
        </div>
      ) : (
        <div className="grid grid-cols-3 gap-2 border-t border-[var(--border-hairline)] pt-2.5">
          <div className="min-w-0">
            <p className="truncate text-[11px] font-medium text-[var(--fg-muted)]">
              {pick("Đang có", "Available")}
            </p>
            <p className="money-num mt-0.5 text-xs font-semibold text-[var(--fg-primary)]">
              {formatMoney(liquid, ccy, { compact: true })}
            </p>
          </div>
          <div className="min-w-0">
            <p className="truncate text-[11px] font-medium text-[var(--fg-muted)]">
              {pick("Hóa đơn tới", "Upcoming bills")}
            </p>
            <p className="money-num mt-0.5 text-xs font-medium text-[var(--fg-secondary)]">
              {formatMoney(upcoming, ccy, { compact: true })}
            </p>
          </div>
          <div className="min-w-0">
            <p className="truncate text-[11px] font-medium text-[var(--fg-muted)]">
              {pick("Tiết kiệm", "Savings goal")}
            </p>
            <p className="money-num mt-0.5 text-xs font-medium text-[var(--fg-secondary)]">
              {formatMoney(savings, ccy, { compact: true })}
            </p>
          </div>
        </div>
      )}
    </div>
  );
}
