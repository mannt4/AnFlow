"use client";

import React from "react";
import { Repeat } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { formatMoney, toNumeric } from "@/lib/format";

interface SubscriptionItem {
  merchant: string;
  cadence: string;
  average_amount_original: string | number;
  currency: string;
  average_amount_base: string | number;
  predicted_next_due_date: string;
  days_until_due: number;
  is_confirmed_obligation: boolean;
  is_ghost_candidate: boolean;
}

interface SubscriptionRadarCardProps {
  data: Record<string, unknown>;
  baseCurrency: string;
}

export function SubscriptionRadarCard({
  data,
  baseCurrency,
}: SubscriptionRadarCardProps) {
  const subs = Array.isArray(data.subscriptions)
    ? (data.subscriptions as SubscriptionItem[])
    : [];
  const monthlyEq = toNumeric(data.total_monthly_equivalent_base as string | number);
  const annualEst = monthlyEq * 12;
  const ccy = String(data.base_currency || baseCurrency || "JPY");

  return (
    <div
      data-testid="genui-subscription-radar"
      className="rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3.5 space-y-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Repeat className="h-3.5 w-3.5 text-[var(--fg-secondary)]" />
          <span className="micro-label">SUBSCRIPTION RADAR</span>
        </div>
        <span className="money-num text-xs font-medium text-[var(--fg-primary)]">
          {formatMoney(monthlyEq, ccy)}/MO ·{" "}
          <span className="text-[var(--fg-muted)]">
            {formatMoney(annualEst, ccy, { compact: true })}/YR
          </span>
        </span>
      </div>

      {subs.length === 0 ? (
        <p className="font-mono text-xs text-[var(--fg-muted)]">
          No recurring charges detected in the lookback window.
        </p>
      ) : (
        <div className="divide-y divide-[var(--border-hairline)] rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-surface)]">
          {subs.slice(0, 6).map((sub, idx) => {
            const dueSoon = sub.days_until_due >= 0 && sub.days_until_due <= 3;
            return (
              <div
                key={`${sub.merchant}-${idx}`}
                className="flex items-center justify-between gap-3 px-3 py-2.5"
              >
                <div className="min-w-0">
                  <p className="truncate text-xs font-medium text-[var(--fg-primary)]">
                    {sub.merchant}
                  </p>
                  <div className="mt-1 flex flex-wrap items-center gap-1.5">
                    <Badge variant="outline">{sub.cadence}</Badge>
                    <span className="font-mono text-[10px] text-[var(--fg-muted)]">
                      NEXT {sub.predicted_next_due_date}
                    </span>
                    {dueSoon && (
                      <Badge variant="warn">IN {sub.days_until_due}D</Badge>
                    )}
                  </div>
                </div>
                <div className="shrink-0 text-right">
                  <p className="money-num text-xs font-semibold text-[var(--fg-primary)]">
                    {formatMoney(sub.average_amount_original, sub.currency)}
                  </p>
                  {sub.is_ghost_candidate && !sub.is_confirmed_obligation && (
                    <p className="font-mono text-[9px] uppercase tracking-[0.1em] text-[var(--accent-warn)]">
                      UNCONFIRMED
                    </p>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
