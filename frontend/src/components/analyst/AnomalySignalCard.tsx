"use client";

import React from "react";
import { Activity } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { formatMoney } from "@/lib/format";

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
}

export function AnomalySignalCard({ data, baseCurrency }: AnomalySignalCardProps) {
  const anomalies = Array.isArray(data.anomalies)
    ? (data.anomalies as AnomalyItem[])
    : [];
  const ccy = String(data.base_currency || baseCurrency || "JPY");

  return (
    <div
      data-testid="genui-anomaly-signal"
      className="rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3.5 space-y-3"
    >
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Activity className="h-3.5 w-3.5 text-[var(--accent-warn)]" />
          <span className="micro-label">ANOMALY SIGNALS</span>
        </div>
        <Badge variant={anomalies.length > 0 ? "warn" : "safe"}>
          {anomalies.length > 0
            ? `${anomalies.length} SPIKE${anomalies.length > 1 ? "S" : ""}`
            : "ALL NORMAL"}
        </Badge>
      </div>

      {anomalies.length === 0 ? (
        <p className="font-mono text-xs text-[var(--fg-secondary)]">
          No category spikes or outlier transactions compared to your 90-day baseline.
        </p>
      ) : (
        <div className="space-y-2">
          {anomalies.slice(0, 4).map((anom, idx) => (
            <div
              key={`${anom.title}-${idx}`}
              className="rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-3 space-y-1.5"
            >
              <div className="flex items-start justify-between gap-2">
                <p className="text-xs font-semibold text-[var(--fg-primary)]">
                  {anom.title}
                </p>
                <Badge variant="warn">{anom.ratio}× BASELINE</Badge>
              </div>
              <div className="flex flex-wrap items-center gap-x-3 gap-y-1 font-mono text-xs">
                <span className="money-num font-semibold text-[var(--fg-primary)]">
                  NOW {formatMoney(anom.current_amount_base, anom.base_currency || ccy)}
                </span>
                <span className="text-[var(--border-strong)]">vs</span>
                <span className="money-num text-[var(--fg-muted)]">
                  BASE {formatMoney(anom.baseline_amount_base, anom.base_currency || ccy)}
                </span>
              </div>
              <p className="text-xs leading-relaxed text-[var(--fg-secondary)]">
                {anom.explanation}
              </p>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
