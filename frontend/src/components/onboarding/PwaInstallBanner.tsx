"use client";

import React, { useEffect, useState } from "react";
import { Download, Smartphone, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useI18n } from "@/lib/i18n";

const STORAGE_PWA_DISMISSED_KEY = "anflow_pwa_banner_dismissed_v1";

interface BeforeInstallPromptEvent extends Event {
  prompt: () => Promise<void>;
  userChoice: Promise<{ outcome: "accepted" | "dismissed"; platform: string }>;
}

type PlatformHint = "ios" | "android" | "desktop";

export function PwaInstallBanner() {
  const { pick } = useI18n();
  const [visible, setVisible] = useState(false);
  const [platform, setPlatform] = useState<PlatformHint>("desktop");
  const [deferredPrompt, setDeferredPrompt] =
    useState<BeforeInstallPromptEvent | null>(null);

  useEffect(() => {
    if (typeof window === "undefined") return;

    const alreadyDismissed =
      window.localStorage.getItem(STORAGE_PWA_DISMISSED_KEY) === "1";
    const isStandalone =
      window.matchMedia("(display-mode: standalone)").matches ||
      Boolean((window.navigator as { standalone?: boolean }).standalone);

    if (alreadyDismissed || isStandalone) {
      setVisible(false);
      return;
    }

    const ua = window.navigator.userAgent;
    if (/iPhone|iPad|iPod/i.test(ua)) {
      setPlatform("ios");
    } else if (/Android/i.test(ua)) {
      setPlatform("android");
    } else {
      setPlatform("desktop");
    }
    setVisible(true);

    const onBeforeInstall = (e: Event) => {
      e.preventDefault();
      setDeferredPrompt(e as BeforeInstallPromptEvent);
    };
    window.addEventListener("beforeinstallprompt", onBeforeInstall);
    return () => {
      window.removeEventListener("beforeinstallprompt", onBeforeInstall);
    };
  }, []);

  const handleDismiss = () => {
    window.localStorage.setItem(STORAGE_PWA_DISMISSED_KEY, "1");
    setVisible(false);
  };

  const handleInstallClick = async () => {
    if (!deferredPrompt) return;
    await deferredPrompt.prompt();
    const choice = await deferredPrompt.userChoice;
    setDeferredPrompt(null);
    if (choice.outcome === "accepted") {
      handleDismiss();
    }
  };

  if (!visible) return null;

  const hintText =
    platform === "ios"
      ? pick(
          'Nhấn Chia sẻ → "Thêm vào MH chính" trên Safari để mở AnFlow nhanh chỉ với 1 chạm.',
          'Tap Share → "Add to Home Screen" in Safari for instant 1-tap access.'
        )
      : platform === "android"
        ? pick(
            'Nhấn Menu (⋮) → "Cài đặt ứng dụng" trên Chrome để dùng nhanh như app.',
            'Tap Menu (⋮) → "Add to Home screen" in Chrome for quick app-like speed.'
          )
        : pick(
            "Thêm vào Màn hình chính trên điện thoại (iOS Safari: Chia sẻ → Thêm vào MH chính · Android Chrome: ⋮ → Cài đặt ứng dụng).",
            "Add to Home Screen on mobile — iOS Safari: Share → Add to Home Screen · Android Chrome: ⋮ → Install app."
          );

  return (
    <aside
      aria-label={pick("Gợi ý cài đặt ứng dụng", "Install App Hint")}
      data-testid="pwa-install-banner"
      className="flex items-start justify-between gap-2.5 rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-4 py-3"
    >
      <div className="flex min-w-0 items-start gap-3">
        <div className="mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-elevated)]">
          <Smartphone className="h-4 w-4 text-[var(--fg-primary)]" />
        </div>
        <div className="min-w-0 space-y-1">
          <p className="micro-label">
            {pick("THÊM VÀO MÀN HÌNH CHÍNH", "ADD TO HOME SCREEN")}
          </p>
          <p className="text-xs leading-relaxed text-[var(--fg-secondary)]">
            {hintText}
          </p>
          {deferredPrompt && (
            <div className="pt-1">
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => void handleInstallClick()}
                className="text-xs font-medium"
              >
                <Download className="h-3.5 w-3.5" />
                {pick("Cài đặt ngay", "Install App")}
              </Button>
            </div>
          )}
        </div>
      </div>

      <button
        type="button"
        onClick={handleDismiss}
        data-testid="dismiss-pwa-banner"
        aria-label={pick("Ẩn gợi ý cài đặt", "Dismiss install hint")}
        className="flex min-h-[44px] min-w-[44px] shrink-0 items-center justify-center rounded-full text-[var(--fg-muted)] transition-colors hover:bg-[var(--bg-subtle)] hover:text-[var(--fg-primary)]"
      >
        <X className="h-4 w-4" />
      </button>
    </aside>
  );
}
