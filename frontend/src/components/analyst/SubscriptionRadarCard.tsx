"use client";

import React from "react";
import { Repeat } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { formatMoney, toNumeric } from "@/lib/format";
import { localizeCadence, useI18n } from "@/lib/i18n";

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
  const { lang, pick } = useI18n();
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
          <span className="micro-label">
            {pick("GÓI ĐĂNG KÝ ĐỊNH KỲ", "RECURRING SUBSCRIPTIONS")}
          </span>
        </div>
        <span className="money-num text-xs font-medium text-[var(--fg-primary)]">
          {formatMoney(monthlyEq, ccy)}
          {pick("/tháng", "/mo")} ·{" "}
          <span className="text-[var(--fg-muted)]">
            {formatMoney(annualEst, ccy, { compact: true })}
            {pick("/năm", "/yr")}
          </span>
        </span>
      </div>

      {subs.length === 0 ? (
        <p className="text-xs text-[var(--fg-muted)]">
          {pick(
            "Chưa phát hiện gói đăng ký hay khoản trừ tiền định kỳ nào gần đây.",
            "No recurring charges detected in your recent history."
          )}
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
                    <Badge variant="outline">
                      {localizeCadence(sub.cadence, lang)}
                    </Badge>
                    <span className="font-mono text-[10px] text-[var(--fg-muted)]">
                      {pick("Kế tiếp", "Next")} {sub.predicted_next_due_date}
                    </span>
                    {dueSoon && (
                      <Badge variant="warn">
                        {pick(`Còn ${sub.days_until_due} ngày`, `In ${sub.days_until_due}d`)}
                      </Badge>
                    )}
                  </div>
                </div>
                <div className="shrink-0 text-right">
                  <p className="money-num text-xs font-semibold text-[var(--fg-primary)]">
                    {formatMoney(sub.average_amount_original, sub.currency)}
                  </p>
                  {sub.is_ghost_candidate && !sub.is_confirmed_obligation && (
                    <p className="mt-0.5 text-[10px] font-medium text-[var(--accent-warn)]">
                      {pick("Chưa xác nhận", "Unconfirmed")}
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
