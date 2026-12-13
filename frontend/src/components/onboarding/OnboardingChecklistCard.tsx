"use client";

import React, { useEffect, useMemo, useState } from "react";
import {
  Check,
  ChevronRight,
  Mail,
  PenLine,
  Smartphone,
  X,
} from "lucide-react";
import { useI18n } from "@/lib/i18n";
import type { AccountItem, UserProfile } from "@/lib/types";
import { cn } from "@/lib/utils";

interface BeforeInstallPromptEvent extends Event {
  prompt: () => Promise<void>;
  userChoice: Promise<{ outcome: "accepted" | "dismissed"; platform: string }>;
}

const JP_EMAIL_BANKS = [
  "mufg",
  "paypay card",
  "rakuten",
  "smbc",
  "amazon jp",
  "wise",
];

interface OnboardingChecklistCardProps {
  user: UserProfile;
  accounts: AccountItem[];
  hasPostOnboardingCapture: boolean;
  onOpenQuickCapture: () => void;
  onOpenAutoForward: () => void;
}

export function OnboardingChecklistCard({
  user,
  accounts,
  hasPostOnboardingCapture,
  onOpenQuickCapture,
  onOpenAutoForward,
}: OnboardingChecklistCardProps) {
  const { pick } = useI18n();
  const storageKey = `anflow_checklist_dismissed_v1_${user.id}`;

  const [dismissed, setDismissed] = useState(true);
  const [isStandalone, setIsStandalone] = useState(false);
  const [platform, setPlatform] = useState<"ios" | "android" | "desktop">("desktop");
  const [showPwaTip, setShowPwaTip] = useState(false);
  const [deferredPrompt, setDeferredPrompt] =
    useState<BeforeInstallPromptEvent | null>(null);

  useEffect(() => {
    if (typeof window === "undefined") return;
    setDismissed(window.localStorage.getItem(storageKey) === "1");

    const standalone =
      window.matchMedia("(display-mode: standalone)").matches ||
      Boolean((window.navigator as { standalone?: boolean }).standalone);
    setIsStandalone(standalone);

    const ua = window.navigator.userAgent;
    if (/iPhone|iPad|iPod/i.test(ua)) {
      setPlatform("ios");
    } else if (/Android/i.test(ua)) {
      setPlatform("android");
    } else {
      setPlatform("desktop");
    }

    const onBeforeInstall = (e: Event) => {
      e.preventDefault();
      setDeferredPrompt(e as BeforeInstallPromptEvent);
    };
    window.addEventListener("beforeinstallprompt", onBeforeInstall);
    return () => {
      window.removeEventListener("beforeinstallprompt", onBeforeInstall);
    };
  }, [storageKey]);

  const detectedJpEmailBanks = useMemo(() => {
    const found = new Set<string>();
    const fromSettings = user.settings_json?.email_autoforward_banks;
    if (Array.isArray(fromSettings)) {
      for (const b of fromSettings) {
        if (typeof b === "string" && b.trim()) found.add(b.trim());
      }
    }
    for (const acct of accounts) {
      const text = `${acct.name} ${acct.institution ?? ""}`.toLowerCase();
      for (const bank of JP_EMAIL_BANKS) {
        if (text.includes(bank)) {
          if (bank === "mufg") found.add("MUFG");
          else if (bank === "paypay card") found.add("PayPay Card");
          else if (bank === "rakuten") found.add("Rakuten");
          else if (bank === "smbc") found.add("SMBC");
          else if (bank === "amazon jp") found.add("Amazon JP");
          else if (bank === "wise") found.add("Wise");
        }
      }
    }
    return Array.from(found);
  }, [user.settings_json, accounts]);

  const step1Done = isStandalone;
  const step2Done = hasPostOnboardingCapture;
  const step3Done = user.gmail_forward_status === "verified";
  const completedCount = Number(step1Done) + Number(step2Done) + Number(step3Done);

  if (dismissed || completedCount === 3) {
    return null;
  }

  const handleDismiss = () => {
    window.localStorage.setItem(storageKey, "1");
    setDismissed(true);
  };

  const handlePwaRowClick = async () => {
    if (step1Done) return;
    if (deferredPrompt) {
      await deferredPrompt.prompt();
      const choice = await deferredPrompt.userChoice;
      setDeferredPrompt(null);
      if (choice.outcome === "accepted") {
        setIsStandalone(true);
      }
      return;
    }
    setShowPwaTip((prev) => !prev);
  };

  const pwaTipCopy =
    platform === "ios"
      ? pick(
          'Trên Safari: nhấn Chia sẻ → "Thêm vào MH chính".',
          'In Safari: tap Share → "Add to Home Screen".'
        )
      : platform === "android"
        ? pick(
            'Trên Chrome: nhấn Menu (⋮) → "Cài đặt ứng dụng".',
            'In Chrome: tap Menu (⋮) → "Install app".'
          )
        : pick(
            "iOS Safari: Chia sẻ → Thêm vào MH chính · Android Chrome: ⋮ → Cài đặt ứng dụng.",
            "iOS Safari: Share → Add to Home Screen · Android Chrome: ⋮ → Install app."
          );

  const emailSubtitle =
    detectedJpEmailBanks.length > 0
      ? pick(
          `Bật tự động nhận email ${detectedJpEmailBanks.slice(0, 2).join(" / ")} trên máy tính`,
          `Turn on auto-email import for ${detectedJpEmailBanks.slice(0, 2).join(" / ")} on desktop`
        )
      : pick(
          "Tự động gom hóa đơn Grab / Shopee / Wise qua Email (tùy chọn)",
          "Auto-collect Grab / Shopee / Wise receipts via Email (optional)"
        );

  return (
    <aside
      aria-label={pick("Checklist hoàn tất thiết lập", "Setup checklist")}
      data-testid="onboarding-checklist-card"
      className="overflow-hidden rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)]"
    >
      {/* Compact Header with 1-tap dismiss */}
      <div className="flex items-center justify-between gap-2 border-b border-[var(--border-hairline)] px-4 py-2.5">
        <div className="flex min-w-0 items-center gap-2">
          <span className="h-2 w-2 shrink-0 rounded-full bg-[var(--accent-safe)]" />
          <p className="truncate text-xs font-semibold text-[var(--fg-primary)]">
            {pick("Hoàn tất để dùng nhàn 100%", "Finish for effortless tracking")}
          </p>
          <span className="money-num shrink-0 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-2 py-0.5 text-[10px] font-medium text-[var(--fg-secondary)]">
            {completedCount}/3
          </span>
        </div>

        <button
          type="button"
          onClick={handleDismiss}
          data-testid="dismiss-checklist-btn"
          aria-label={pick("Ẩn danh sách gợi ý", "Dismiss checklist")}
          className="flex min-h-[44px] min-w-[44px] shrink-0 items-center justify-center rounded-full text-[var(--fg-muted)] transition-colors hover:bg-[var(--bg-subtle)] hover:text-[var(--fg-primary)]"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      {/* 3 Compact Hairline Action Rows */}
      <div className="divide-y divide-[var(--border-hairline)]">
        {/* Step 1: Add to Home Screen (PWA) */}
        <div>
          <button
            type="button"
            onClick={() => void handlePwaRowClick()}
            data-testid="checklist-step-pwa"
            className="flex min-h-[52px] w-full items-center justify-between gap-3 px-4 py-2.5 text-left transition-colors hover:bg-[var(--bg-elevated)]"
          >
            <div className="flex min-w-0 items-center gap-3">
              <span
                className={cn(
                  "flex h-6 w-6 shrink-0 items-center justify-center rounded-full border",
                  step1Done
                    ? "border-[var(--accent-safe)] bg-[var(--accent-safe)] text-white"
                    : "border-[var(--border-strong)] bg-[var(--bg-elevated)] text-[var(--fg-secondary)]"
                )}
              >
                {step1Done ? <Check className="h-3.5 w-3.5" /> : <Smartphone className="h-3.5 w-3.5" />}
              </span>
              <div className="min-w-0">
                <p
                  className={cn(
                    "truncate text-xs font-medium",
                    step1Done
                      ? "line-through text-[var(--fg-muted)]"
                      : "text-[var(--fg-primary)]"
                  )}
                >
                  {pick("Cài AnFlow ra màn hình chính", "Add AnFlow to Home Screen")}
                </p>
                <p className="truncate text-[11px] text-[var(--fg-muted)]">
                  {step1Done
                    ? pick("Đã cài sẵn như ứng dụng", "Installed on Home Screen")
                    : deferredPrompt
                      ? pick("Chạm để cài đặt 1 chạm", "Tap for 1-tap install")
                      : pick("Mở nhanh 1 chạm như ứng dụng", "Open in 1 tap like a native app")}
                </p>
              </div>
            </div>
            {!step1Done && <ChevronRight className="h-4 w-4 shrink-0 text-[var(--fg-muted)]" />}
          </button>
          {showPwaTip && !step1Done && (
            <div className="border-t border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-4 py-2 text-[11px] text-[var(--fg-secondary)]">
              {pwaTipCopy}
            </div>
          )}
        </div>

        {/* Step 2: Log 1 expense today */}
        <button
          type="button"
          onClick={onOpenQuickCapture}
          data-testid="checklist-step-capture"
          className="flex min-h-[52px] w-full items-center justify-between gap-3 px-4 py-2.5 text-left transition-colors hover:bg-[var(--bg-elevated)]"
        >
          <div className="flex min-w-0 items-center gap-3">
            <span
              className={cn(
                "flex h-6 w-6 shrink-0 items-center justify-center rounded-full border",
                step2Done
                  ? "border-[var(--accent-safe)] bg-[var(--accent-safe)] text-white"
                  : "border-[var(--border-strong)] bg-[var(--bg-elevated)] text-[var(--fg-secondary)]"
              )}
            >
              {step2Done ? <Check className="h-3.5 w-3.5" /> : <PenLine className="h-3.5 w-3.5" />}
            </span>
            <div className="min-w-0">
              <p
                className={cn(
                  "truncate text-xs font-medium",
                  step2Done
                    ? "line-through text-[var(--fg-muted)]"
                    : "text-[var(--fg-primary)]"
                )}
              >
                {pick("Ghi thêm 1 khoản chi hôm nay", "Log 1 expense today")}
              </p>
              <p className="truncate text-[11px] text-[var(--fg-muted)]">
                {step2Done
                  ? pick("Đã ghi khoản chi mới", "Logged a new expense")
                  : pick("Gõ nhanh, chụp ảnh hoặc nói 3 giây", "Quick note, screenshot, or 3s voice")}
              </p>
            </div>
          </div>
          {!step2Done && <ChevronRight className="h-4 w-4 shrink-0 text-[var(--fg-muted)]" />}
        </button>

        {/* Step 3: Smart Bank-Aware Email Auto-Forward */}
        <button
          type="button"
          onClick={onOpenAutoForward}
          data-testid="checklist-step-email"
          className="flex min-h-[52px] w-full items-center justify-between gap-3 px-4 py-2.5 text-left transition-colors hover:bg-[var(--bg-elevated)]"
        >
          <div className="flex min-w-0 items-center gap-3">
            <span
              className={cn(
                "flex h-6 w-6 shrink-0 items-center justify-center rounded-full border",
                step3Done
                  ? "border-[var(--accent-safe)] bg-[var(--accent-safe)] text-white"
                  : "border-[var(--border-strong)] bg-[var(--bg-elevated)] text-[var(--fg-secondary)]"
              )}
            >
              {step3Done ? <Check className="h-3.5 w-3.5" /> : <Mail className="h-3.5 w-3.5" />}
            </span>
            <div className="min-w-0">
              <p
                className={cn(
                  "truncate text-xs font-medium",
                  step3Done
                    ? "line-through text-[var(--fg-muted)]"
                    : "text-[var(--fg-primary)]"
                )}
              >
                {pick("Tự động nhận hóa đơn qua Email", "Auto-import receipts via Email")}
              </p>
              <p className="truncate text-[11px] text-[var(--fg-muted)]">
                {step3Done
                  ? pick("Đã bật tự động ghi từ Email", "Email auto-import active")
                  : emailSubtitle}
              </p>
            </div>
          </div>
          {!step3Done && <ChevronRight className="h-4 w-4 shrink-0 text-[var(--fg-muted)]" />}
        </button>
      </div>
    </aside>
  );
}
