"use client";

import React from "react";
import { Activity } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { formatMoney } from "@/lib/format";
import { resolveCategoryLabel, useI18n } from "@/lib/i18n";
import type { CategoryItem } from "@/lib/types";

interface AnomalyItem {
  anomaly_type: string;
  title: string;
  category_slug: string | null;
  merchant: string | null;
  current_amount_base: string | number;
  baseline_amount_base: string | number;
  ratio: string | number;
  base_currency: string;
  explanation: string;
}

interface AnomalySignalCardProps {
  data: Record<string, unknown>;
  baseCurrency: string;
  categories?: CategoryItem[];
}

export function AnomalySignalCard({
  data,
  baseCurrency,
  categories,
}: AnomalySignalCardProps) {
  const { lang, pick } = useI18n();
  const anomalies = Array.isArray(data.anomalies)
    ? (data.anomalies as AnomalyItem[])
    : [];
  const ccy = String(data.base_currency || baseCurrency || "JPY");

  const renderTitle = (anom: AnomalyItem): string => {
    if (anom.anomaly_type === "category_spike") {
      const catLabel = resolveCategoryLabel(anom.category_slug, lang, categories);
      return pick(`Tăng đột biến ở mục ${catLabel}`, `Spending spike in ${catLabel}`);
    }
    if (anom.merchant) {
      return pick(`Khoản chi lớn tại ${anom.merchant}`, `Large charge at ${anom.merchant}`);
    }
    return anom.title;
  };

  const renderSummary = (anom: AnomalyItem, effCcy: string): string => {
    const curStr = formatMoney(anom.current_amount_base, effCcy);
    const baseStr = formatMoney(anom.baseline_amount_base, effCcy);
    if (anom.anomaly_type === "category_spike") {
      const catLabel = resolveCategoryLabel(anom.category_slug, lang, categories);
      return pick(
        `30 ngày gần đây mục ${catLabel} đạt ${curStr}, cao gấp ${anom.ratio} lần mức thường lệ (${baseStr}).`,
        `${catLabel} reached ${curStr} over the last 30 days, ${anom.ratio}× your usual ${baseStr}.`
      );
    }
    const merch = anom.merchant || anom.title;
    return pick(
      `Giao dịch ${curStr} tại ${merch} cao gấp ${anom.ratio} lần mức chi thông thường (${baseStr}).`,
      `Charge of ${curStr} at ${merch} is ${anom.ratio}× your typical ${baseStr}.`
    );
  };

  return (
    <div
      data-testid="genui-anomaly-signal"
      className="rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3.5 space-y-3"
    >
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Activity className="h-3.5 w-3.5 text-[var(--accent-warn)]" />
          <span className="micro-label">
            {pick("CHI TIÊU BẤT THƯỜNG", "UNUSUAL SPENDING")}
          </span>
        </div>
        <Badge variant={anomalies.length > 0 ? "warn" : "safe"}>
          {anomalies.length > 0
            ? pick(
                `${anomalies.length} khoản tăng cao`,
                `${anomalies.length} spike${anomalies.length > 1 ? "s" : ""}`
              )
            : pick("Ổn định", "All normal")}
        </Badge>
      </div>

      {anomalies.length === 0 ? (
        <p className="text-xs text-[var(--fg-secondary)]">
          {pick(
            "Chi tiêu gần đây của bạn rất ổn định, chưa có khoản nào tăng bất thường so với 3 tháng qua.",
            "No spending spikes compared to your usual 90-day habits."
          )}
        </p>
      ) : (
        <div className="space-y-2">
          {anomalies.slice(0, 4).map((anom, idx) => {
            const effCcy = anom.base_currency || ccy;
            return (
              <div
                key={`${anom.title}-${idx}`}
                className="rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-3 space-y-1.5"
              >
                <div className="flex items-start justify-between gap-2">
                  <p className="text-xs font-semibold text-[var(--fg-primary)]">
                    {renderTitle(anom)}
                  </p>
                  <Badge variant="warn" className="shrink-0">
                    {pick(`Gấp ${anom.ratio}×`, `${anom.ratio}× usual`)}
                  </Badge>
                </div>
                <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1 text-xs">
                  <span className="money-num font-semibold text-[var(--fg-primary)]">
                    {pick("Gần đây", "Now")} {formatMoney(anom.current_amount_base, effCcy)}
                  </span>
                  <span className="text-[var(--border-strong)]">·</span>
                  <span className="money-num text-[var(--fg-muted)]">
                    {pick("Thường lệ", "Usual")} {formatMoney(anom.baseline_amount_base, effCcy)}
                  </span>
                </div>
                <p className="text-xs leading-relaxed text-[var(--fg-secondary)]">
                  {renderSummary(anom, effCcy)}
                </p>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
