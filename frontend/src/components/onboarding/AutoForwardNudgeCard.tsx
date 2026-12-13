"use client";

import React, { useEffect, useState } from "react";
import { ArrowRight, Mail, X } from "lucide-react";
import { useI18n } from "@/lib/i18n";

interface AutoForwardNudgeCardProps {
  userId: string;
  onOpenAutoForward: () => void;
}

export function AutoForwardNudgeCard({
  userId,
  onOpenAutoForward,
}: AutoForwardNudgeCardProps) {
  const { pick } = useI18n();
  const storageKey = `anflow_autoforward_nudge_dismissed_${userId}`;
  const [dismissed, setDismissed] = useState(true);

  useEffect(() => {
    if (typeof window === "undefined") return;
    setDismissed(window.localStorage.getItem(storageKey) === "1");
  }, [storageKey]);

  const handleDismiss = () => {
    window.localStorage.setItem(storageKey, "1");
    setDismissed(true);
  };

  if (dismissed) return null;

  return (
    <aside
      aria-label={pick("Gợi ý tự động ghi từ Email", "Auto-Log Email Upgrade")}
      data-testid="autoforward-nudge-card"
      className="flex items-start justify-between gap-2.5 rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-4 py-3"
    >
      <div className="flex min-w-0 items-start gap-3">
        <div className="mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-elevated)]">
          <Mail className="h-4 w-4 text-[var(--fg-primary)]" />
        </div>
        <div className="min-w-0 space-y-1">
          <div className="flex items-center gap-1.5">
            <span className="h-1.5 w-1.5 rounded-full bg-[var(--accent-safe)]" />
            <span className="micro-label">
              {pick("TỰ ĐỘNG GHI TỪ EMAIL", "AUTO-LOG FROM EMAIL")}
            </span>
          </div>
          <p className="text-xs leading-relaxed text-[var(--fg-secondary)]">
            {pick(
              "Khi mở máy tính, bạn có thể chuyển tiếp tự động email thẻ Nhật (MUFG, PayPay Card, Rakuten) hoặc biên lai Grab, Shopee, Wise trong 30 giây.",
              "Next time you're on desktop, forward Japan card alerts (MUFG, PayPay Card, Rakuten) or Grab, Shopee, and Wise receipts in 30 seconds — no bank passwords."
            )}
          </p>
          <button
            type="button"
            onClick={onOpenAutoForward}
            data-testid="autoforward-nudge-cta"
            className="inline-flex min-h-[44px] items-center gap-1.5 text-xs font-semibold text-[var(--accent-safe)] hover:underline"
          >
            {pick("Xem hướng dẫn cài đặt", "Open email setup guide")}
            <ArrowRight className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      <button
        type="button"
        onClick={handleDismiss}
        data-testid="dismiss-autoforward-nudge"
        aria-label={pick("Ẩn gợi ý", "Dismiss auto-forward nudge")}
        className="flex min-h-[44px] min-w-[44px] shrink-0 items-center justify-center rounded-full text-[var(--fg-muted)] transition-colors hover:bg-[var(--bg-subtle)] hover:text-[var(--fg-primary)]"
      >
        <X className="h-4 w-4" />
      </button>
    </aside>
  );
}
