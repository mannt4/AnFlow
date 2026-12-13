"use client";

import React, { useMemo, useState } from "react";
import {
  ArrowLeft,
  ArrowLeftRight,
  ArrowRight,
  Check,
  Images,
  Mic,
  Plus,
  X,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { completeOnboarding } from "@/lib/api";
import { convertCurrencyDisplay, formatMoney } from "@/lib/format";
import { localizeAccountType, useI18n } from "@/lib/i18n";
import type { OnboardingAccountInput, OnboardingResponse } from "@/lib/types";
import { cn } from "@/lib/utils";

type StepNumber = 1 | 2 | 3;
type PrimaryCurrency = "JPY" | "VND";
type AccountKind = "bank" | "credit_card" | "e_wallet" | "cash";

interface WalletPreset {
  id: string;
  labelVi: string;
  labelEn: string;
  institution: string;
  accountType: AccountKind;
  defaultCurrency: PrimaryCurrency | "BASE";
  region: "JP" | "VN" | "BOTH";
}

interface StarterWalletDraft {
  id: string;
  name: string;
  institution: string;
  accountType: AccountKind;
  currency: PrimaryCurrency;
  balanceRaw: string;
}

const WALLET_PRESETS: WalletPreset[] = [
  {
    id: "mufg",
    labelVi: "MUFG",
    labelEn: "MUFG",
    institution: "MUFG",
    accountType: "bank",
    defaultCurrency: "JPY",
    region: "JP",
  },
  {
    id: "paypay",
    labelVi: "PayPay",
    labelEn: "PayPay",
    institution: "PayPay",
    accountType: "e_wallet",
    defaultCurrency: "JPY",
    region: "JP",
  },
  {
    id: "pasmo",
    labelVi: "PASMO",
    labelEn: "PASMO",
    institution: "PASMO",
    accountType: "e_wallet",
    defaultCurrency: "JPY",
    region: "JP",
  },
  {
    id: "vcb",
    labelVi: "VCB",
    labelEn: "VCB",
    institution: "Vietcombank",
    accountType: "bank",
    defaultCurrency: "VND",
    region: "VN",
  },
  {
    id: "momo",
    labelVi: "MoMo",
    labelEn: "MoMo",
    institution: "MoMo",
    accountType: "e_wallet",
    defaultCurrency: "VND",
    region: "VN",
  },
  {
    id: "cash",
    labelVi: "Tiền mặt",
    labelEn: "Cash",
    institution: "Cash",
    accountType: "cash",
    defaultCurrency: "BASE",
    region: "BOTH",
  },
];

function parseNumericInput(raw: string): number {
  const cleaned = raw.replace(/[^\d.]/g, "");
  if (!cleaned) return 0;
  const val = Number.parseFloat(cleaned);
  return Number.isFinite(val) && val >= 0 ? val : 0;
}

function getDaysRemainingInMonth(timezone: string): number {
  try {
    const parts = new Intl.DateTimeFormat("en-CA", {
      timeZone: timezone,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    }).formatToParts(new Date());
    const year = Number(parts.find((p) => p.type === "year")?.value ?? 2026);
    const month = Number(parts.find((p) => p.type === "month")?.value ?? 1);
    const day = Number(parts.find((p) => p.type === "day")?.value ?? 1);
    const lastDay = new Date(year, month, 0).getDate();
    return Math.max(1, lastDay - day + 1);
  } catch {
    const now = new Date();
    const lastDay = new Date(now.getFullYear(), now.getMonth() + 1, 0).getDate();
    return Math.max(1, lastDay - now.getDate() + 1);
  }
}

function makeDraftFromPreset(
  preset: WalletPreset,
  baseCurrency: PrimaryCurrency,
  lang: "vi" | "en"
): StarterWalletDraft {
  return {
    id: preset.id,
    name: lang === "vi" ? preset.labelVi : preset.labelEn,
    institution: preset.institution,
    accountType: preset.accountType,
    currency:
      preset.defaultCurrency === "BASE" ? baseCurrency : preset.defaultCurrency,
    balanceRaw: "",
  };
}

export interface QuickOnboardingCardProps {
  token: string;
  initialBaseCurrency: string;
  jpyToVndRate: number;
  onCompleted: (
    res: OnboardingResponse,
    nextAction: "screenshot" | "voice" | "skip"
  ) => void;
  onToast: (text: string, tone?: "safe" | "neutral" | "warn") => void;
}

export function QuickOnboardingCard({
  token,
  initialBaseCurrency,
  jpyToVndRate,
  onCompleted,
  onToast,
}: QuickOnboardingCardProps) {
  const { lang, pick } = useI18n();
  const normalizedInitial: PrimaryCurrency =
    initialBaseCurrency.toUpperCase() === "VND" ? "VND" : "JPY";

  const [step, setStep] = useState<StepNumber>(1);
  const [baseCurrency, setBaseCurrency] =
    useState<PrimaryCurrency>(normalizedInitial);
  const [timezone, setTimezone] = useState<string>(
    normalizedInitial === "VND" ? "Asia/Ho_Chi_Minh" : "Asia/Tokyo"
  );
  const [wallets, setWallets] = useState<StarterWalletDraft[]>(() => [
    makeDraftFromPreset(
      WALLET_PRESETS.find((p) =>
        normalizedInitial === "VND" ? p.id === "vcb" : p.id === "mufg"
      ) ?? WALLET_PRESETS[0],
      normalizedInitial,
      lang
    ),
  ]);
  const [fixedBillsRaw, setFixedBillsRaw] = useState("");
  const [savingsTargetRaw, setSavingsTargetRaw] = useState("");
  const [skippedStep2, setSkippedStep2] = useState(false);
  const [submittingAction, setSubmittingAction] = useState<
    "screenshot" | "voice" | "skip" | null
  >(null);
  const [error, setError] = useState<string | null>(null);

  const orderedPresets = useMemo(() => {
    if (baseCurrency === "VND") {
      return [
        ...WALLET_PRESETS.filter((p) => p.region === "VN"),
        ...WALLET_PRESETS.filter((p) => p.region === "BOTH"),
        ...WALLET_PRESETS.filter((p) => p.region === "JP"),
      ];
    }
    return [
      ...WALLET_PRESETS.filter((p) => p.region === "JP"),
      ...WALLET_PRESETS.filter((p) => p.region === "BOTH"),
      ...WALLET_PRESETS.filter((p) => p.region === "VN"),
    ];
  }, [baseCurrency]);

  const handleSelectRegion = (ccy: PrimaryCurrency) => {
    const nextTz = ccy === "VND" ? "Asia/Ho_Chi_Minh" : "Asia/Tokyo";
    setBaseCurrency(ccy);
    setTimezone(nextTz);
    setError(null);

    const hasEnteredAnyValue =
      wallets.some((w) => w.balanceRaw.trim() !== "") ||
      fixedBillsRaw.trim() !== "" ||
      savingsTargetRaw.trim() !== "";
    if (!hasEnteredAnyValue) {
      const primaryPreset =
        WALLET_PRESETS.find((p) => (ccy === "VND" ? p.id === "vcb" : p.id === "mufg")) ??
        WALLET_PRESETS[0];
      setWallets([makeDraftFromPreset(primaryPreset, ccy, lang)]);
    }

    setStep(2);
  };

  const handleTogglePreset = (preset: WalletPreset) => {
    setSkippedStep2(false);
    setWallets((prev) => {
      const exists = prev.some((w) => w.id === preset.id);
      if (exists) {
        if (prev.length <= 1) return prev;
        return prev.filter((w) => w.id !== preset.id);
      }
      if (prev.length >= 3) {
        return [...prev.slice(0, 2), makeDraftFromPreset(preset, baseCurrency, lang)];
      }
      return [...prev, makeDraftFromPreset(preset, baseCurrency, lang)];
    });
  };

  const handleWalletBalanceChange = (id: string, value: string) => {
    setSkippedStep2(false);
    const sanitized = value.replace(/[^\d.,]/g, "");
    setWallets((prev) =>
      prev.map((w) => (w.id === id ? { ...w, balanceRaw: sanitized } : w))
    );
  };

  const handleWalletCurrencyToggle = (id: string) => {
    setSkippedStep2(false);
    setWallets((prev) =>
      prev.map((w) =>
        w.id === id
          ? { ...w, currency: w.currency === "JPY" ? "VND" : "JPY" }
          : w
      )
    );
  };

  const handleRemoveWallet = (id: string) => {
    setWallets((prev) => {
      if (prev.length <= 1) return prev;
      return prev.filter((w) => w.id !== id);
    });
  };

  const preview = useMemo(() => {
    const daysRemaining = getDaysRemainingInMonth(timezone);
    const liquidTotal = wallets.reduce((acc, w) => {
      const amt = parseNumericInput(w.balanceRaw);
      if (amt <= 0) return acc;
      return (
        acc +
        convertCurrencyDisplay(amt, w.currency, baseCurrency, jpyToVndRate)
      );
    }, 0);
    const bills = parseNumericInput(fixedBillsRaw);
    const savings = parseNumericInput(savingsTargetRaw);
    const safeTotal = liquidTotal - bills - savings;
    const safeDaily = safeTotal / daysRemaining;
    const activeWalletsCount = wallets.filter(
      (w) => parseNumericInput(w.balanceRaw) > 0
    ).length;

    return {
      daysRemaining,
      liquidTotal,
      bills,
      savings,
      safeTotal,
      safeDaily,
      activeWalletsCount,
      hasLiquid: liquidTotal > 0,
      isTight: liquidTotal > 0 && safeTotal <= 0,
    };
  }, [
    wallets,
    fixedBillsRaw,
    savingsTargetRaw,
    baseCurrency,
    timezone,
    jpyToVndRate,
  ]);

  const handleFinish = async (action: "screenshot" | "voice" | "skip") => {
    setSubmittingAction(action);
    setError(null);

    try {
      const starterAccounts: OnboardingAccountInput[] = skippedStep2
        ? []
        : wallets
            .filter((w) => parseNumericInput(w.balanceRaw) > 0)
            .map((w) => ({
              name: w.name,
              institution: w.institution,
              currency: w.currency,
              account_type: w.accountType,
              opening_balance: String(parseNumericInput(w.balanceRaw)),
            }));

      const billsVal = skippedStep2 ? 0 : parseNumericInput(fixedBillsRaw);
      const savingsVal = skippedStep2 ? 0 : parseNumericInput(savingsTargetRaw);

      const res = await completeOnboarding(token, {
        base_currency: baseCurrency,
        timezone,
        accounts: starterAccounts,
        monthly_fixed_bills: billsVal > 0 ? String(billsVal) : null,
        monthly_savings_target: String(savingsVal),
        onboarding_completed: true,
      });

      onCompleted(res, action);
    } catch (err) {
      const msg =
        err instanceof Error
          ? err.message
          : pick("Không thể lưu thiết lập. Vui lòng thử lại.", "Could not save setup. Please try again.");
      setError(msg);
      onToast(msg, "warn");
    } finally {
      setSubmittingAction(null);
    }
  };

  const stepMeta: Record<StepNumber, { title: string; subtitle: string }> = {
    1: {
      title: pick("Chọn đơn vị tiền chính của bạn", "Choose your main currency"),
      subtitle: pick(
        "AnFlow sẽ quy đổi hạn mức chi tiêu mỗi ngày theo đồng tiền này để bạn dễ theo dõi nhất.",
        "AnFlow shows your daily safe-to-spend limit in this currency so everything stays easy to read."
      ),
    },
    2: {
      title: pick("Số dư hiện tại & khoản cố định", "Current balance & fixed bills"),
      subtitle: pick(
        "Cho AnFlow biết sơ qua số tiền bạn đang có và hóa đơn cố định (tiền nhà, điện thoại) để tính giúp bạn mỗi ngày tiêu bao nhiêu là an tâm. Bạn có thể bỏ qua bước này.",
        "Share 1–2 wallet balances and fixed bills (rent, phone) so AnFlow can calculate how much you can spend safely each day. You can skip this anytime."
      ),
    },
    3: {
      title: pick("Thử ghi khoản chi đầu tiên trong 10 giây", "Log your first expense in 10 seconds"),
      subtitle: pick(
        "Không cần cài đặt phức tạp. Chọn 1 ảnh chụp lịch sử giao dịch hoặc nói nhanh ngay trên điện thoại.",
        "No complicated setup needed. Drop one transaction history screenshot or speak a quick 3-second note."
      ),
    },
  };

  const billsPlaceholder = baseCurrency === "VND" ? "6,000,000" : "85,000";
  const savingsPlaceholder = baseCurrency === "VND" ? "3,000,000" : "30,000";

  return (
    <section
      aria-label={pick("Thiết lập nhanh", "Quick Onboarding")}
      data-testid="quick-onboarding-card"
      className="overflow-hidden rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)]"
    >
      {/* Subtle Nothing .bg-dot-matrix Header Band */}
      <div className="relative overflow-hidden border-b border-[var(--border-hairline)] bg-[var(--bg-surface)] px-5 py-4">
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-0 bg-dot-matrix opacity-[0.06] dark:opacity-[0.09]"
        />
        <div className="relative z-10 space-y-3">
          <div className="flex items-center justify-between gap-2">
            <div className="flex min-w-0 items-center gap-2">
              <span className="h-2 w-2 shrink-0 rounded-full bg-[var(--accent-safe)]" />
              <span className="micro-label whitespace-nowrap tracking-[0.1em]">
                {pick("THIẾT LẬP NHANH · 30S", "QUICK SETUP · 30S")}
              </span>
            </div>
            <span
              data-testid="onboarding-step-indicator"
              className="money-num shrink-0 text-[11px] font-medium uppercase tracking-[0.12em] text-[var(--fg-primary)]"
            >
              {pick(`BƯỚC 0${step} / 03`, `STEP 0${step} / 03`)}
            </span>
          </div>

          {/* Monochrome 3-segment hardware step indicator */}
          <div className="grid grid-cols-3 gap-1.5" aria-hidden="true">
            {([1, 2, 3] as StepNumber[]).map((idx) => (
              <div
                key={idx}
                className={cn(
                  "h-1 rounded-full transition-colors duration-200",
                  idx <= step
                    ? "bg-[var(--fg-primary)]"
                    : "bg-[var(--bg-subtle)]"
                )}
              />
            ))}
          </div>

          <div>
            <h1 className="text-lg font-semibold tracking-tight text-[var(--fg-primary)]">
              {stepMeta[step].title}
            </h1>
            <p className="mt-1 text-xs leading-relaxed text-[var(--fg-secondary)]">
              {stepMeta[step].subtitle}
            </p>
          </div>
        </div>
      </div>

      {/* Step Body */}
      <div className="p-5 space-y-4">
        {/* STEP 1 — CURRENCY & REGION (1 TAP) */}
        {step === 1 && (
          <div className="space-y-3.5" data-testid="onboarding-step-1">
            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
              <button
                type="button"
                onClick={() => handleSelectRegion("JPY")}
                data-testid="onboarding-currency-jpy"
                className={cn(
                  "flex min-h-[76px] w-full items-center justify-between gap-3 rounded-[14px] border px-4 py-3.5 text-left transition-colors active:scale-[0.99]",
                  baseCurrency === "JPY"
                    ? "border-[var(--fg-primary)] bg-[var(--bg-elevated)]"
                    : "border-[var(--border-hairline)] bg-[var(--bg-surface)] hover:border-[var(--border-strong)]"
                )}
              >
                <div className="flex min-w-0 items-center gap-3">
                  <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] font-mono text-lg font-semibold text-[var(--fg-primary)]">
                    ¥
                  </div>
                  <div className="min-w-0">
                    <p className="text-sm font-semibold text-[var(--fg-primary)]">
                      JPY ¥{" "}
                      <span className="font-normal text-[var(--fg-secondary)]">
                        {pick("(Nhật Bản)", "(Japan)")}
                      </span>
                    </p>
                    <p className="mt-0.5 truncate font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--fg-muted)]">
                      MUFG · PAYPAY · PASMO
                    </p>
                  </div>
                </div>
                <ArrowRight className="h-4 w-4 shrink-0 text-[var(--fg-secondary)]" />
              </button>

              <button
                type="button"
                onClick={() => handleSelectRegion("VND")}
                data-testid="onboarding-currency-vnd"
                className={cn(
                  "flex min-h-[76px] w-full items-center justify-between gap-3 rounded-[14px] border px-4 py-3.5 text-left transition-colors active:scale-[0.99]",
                  baseCurrency === "VND"
                    ? "border-[var(--fg-primary)] bg-[var(--bg-elevated)]"
                    : "border-[var(--border-hairline)] bg-[var(--bg-surface)] hover:border-[var(--border-strong)]"
                )}
              >
                <div className="flex min-w-0 items-center gap-3">
                  <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] font-mono text-lg font-semibold text-[var(--fg-primary)]">
                    ₫
                  </div>
                  <div className="min-w-0">
                    <p className="text-sm font-semibold text-[var(--fg-primary)]">
                      VND ₫{" "}
                      <span className="font-normal text-[var(--fg-secondary)]">
                        {pick("(Việt Nam)", "(Vietnam)")}
                      </span>
                    </p>
                    <p className="mt-0.5 truncate font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--fg-muted)]">
                      {pick("VCB · MOMO · TIỀN MẶT", "VCB · MOMO · CASH")}
                    </p>
                  </div>
                </div>
                <ArrowRight className="h-4 w-4 shrink-0 text-[var(--fg-secondary)]" />
              </button>
            </div>

            <div className="flex items-start gap-2.5 rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-3.5 py-2.5">
              <ArrowLeftRight className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[var(--accent-safe)]" />
              <p className="text-xs leading-relaxed text-[var(--fg-secondary)]">
                {pick(
                  "Bạn vẫn ghi chi tiêu song song cả Yên (¥) và VND (₫) tự động — và có thể đổi đơn vị tiền hiển thị bất cứ lúc nào ở thanh trên cùng.",
                  "Multi-currency JPY (¥) + VND (₫) works automatically either way — switch your display currency anytime from the top bar."
                )}
              </p>
            </div>
          </div>
        )}

        {/* STEP 2 — QUICK STARTING SNAPSHOT (SKIPPABLE) */}
        {step === 2 && (
          <div className="space-y-4" data-testid="onboarding-step-2">
            {/* Preset Starter Wallet Chips */}
            <div className="space-y-2">
              <div className="flex items-center justify-between gap-2">
                <span className="micro-label">
                  {pick("CHỌN 1–3 VÍ ĐANG DÙNG", "STARTER WALLETS (1–3)")}
                </span>
                <span className="text-[11px] text-[var(--fg-muted)]">
                  {pick("Chạm để thêm / bớt", "Tap to add / remove")}
                </span>
              </div>
              <div className="flex flex-wrap gap-1.5">
                {orderedPresets.map((preset) => {
                  const isActive = wallets.some((w) => w.id === preset.id);
                  return (
                    <button
                      key={preset.id}
                      type="button"
                      onClick={() => handleTogglePreset(preset)}
                      data-testid={`preset-chip-${preset.id}`}
                      className={cn(
                        "inline-flex min-h-[44px] items-center gap-1.5 rounded-full border px-3.5 text-xs font-medium transition-colors",
                        isActive
                          ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                          : "border-[var(--border-hairline)] bg-[var(--bg-elevated)] text-[var(--fg-secondary)] hover:border-[var(--border-strong)] hover:text-[var(--fg-primary)]"
                      )}
                    >
                      {isActive ? (
                        <Check className="h-3.5 w-3.5" />
                      ) : (
                        <Plus className="h-3.5 w-3.5" />
                      )}
                      {lang === "vi" ? preset.labelVi : preset.labelEn}
                    </button>
                  );
                })}
              </div>
            </div>

            {/* Wallet Opening Balance Inputs */}
            <div className="space-y-2.5">
              {wallets.map((w) => (
                <div
                  key={w.id}
                  className="flex items-center gap-2 rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-2"
                >
                  <div className="min-w-0 pl-1.5">
                    <p className="truncate text-xs font-semibold text-[var(--fg-primary)]">
                      {w.name}
                    </p>
                    <p className="text-[10px] text-[var(--fg-muted)]">
                      {localizeAccountType(w.accountType, lang)}
                    </p>
                  </div>

                  <button
                    type="button"
                    onClick={() => handleWalletCurrencyToggle(w.id)}
                    aria-label={pick(
                      `Đổi tiền tệ cho ${w.name}`,
                      `Toggle currency for ${w.name}`
                    )}
                    className="ml-auto flex min-h-[44px] shrink-0 items-center rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-2.5 font-mono text-[11px] font-medium text-[var(--fg-secondary)] hover:border-[var(--border-strong)] hover:text-[var(--fg-primary)]"
                  >
                    {w.currency}
                  </button>

                  <div className="w-[126px] shrink-0 sm:w-[164px]">
                    <Input
                      inputMode="numeric"
                      value={w.balanceRaw}
                      onChange={(e) =>
                        handleWalletBalanceChange(w.id, e.target.value)
                      }
                      data-testid={`wallet-balance-${w.id}`}
                      aria-label={pick(
                        `Số dư hiện tại của ${w.name}`,
                        `${w.name} opening balance`
                      )}
                      placeholder={w.currency === "VND" ? "15,000,000" : "200,000"}
                      className="font-mono text-right text-sm tabular-nums"
                    />
                  </div>

                  {wallets.length > 1 && (
                    <button
                      type="button"
                      onClick={() => handleRemoveWallet(w.id)}
                      aria-label={pick(`Xóa ${w.name}`, `Remove ${w.name}`)}
                      className="flex min-h-[44px] min-w-[44px] shrink-0 items-center justify-center rounded-full text-[var(--fg-muted)] hover:bg-[var(--bg-subtle)] hover:text-[var(--fg-primary)]"
                    >
                      <X className="h-4 w-4" />
                    </button>
                  )}
                </div>
              ))}
            </div>

            {/* Optional Monthly Fixed Bills & Savings Target */}
            <div className="grid grid-cols-2 gap-2.5">
              <div className="min-w-0 space-y-1.5">
                <label
                  htmlFor="onboarding-fixed-bills"
                  className="block truncate text-[11px] font-medium text-[var(--fg-secondary)]"
                >
                  {pick("Hóa đơn cố định / tháng", "Fixed bills / mo")}
                </label>
                <Input
                  id="onboarding-fixed-bills"
                  inputMode="numeric"
                  value={fixedBillsRaw}
                  onChange={(e) => {
                    setSkippedStep2(false);
                    setFixedBillsRaw(e.target.value.replace(/[^\d.,]/g, ""));
                  }}
                  data-testid="onboarding-fixed-bills-input"
                  placeholder={billsPlaceholder}
                  className="font-mono text-sm tabular-nums"
                />
              </div>

              <div className="min-w-0 space-y-1.5">
                <label
                  htmlFor="onboarding-savings-target"
                  className="block truncate text-[11px] font-medium text-[var(--fg-secondary)]"
                >
                  {pick("Tiết kiệm mong muốn / tháng", "Savings goal / mo")}
                </label>
                <Input
                  id="onboarding-savings-target"
                  inputMode="numeric"
                  value={savingsTargetRaw}
                  onChange={(e) => {
                    setSkippedStep2(false);
                    setSavingsTargetRaw(e.target.value.replace(/[^\d.,]/g, ""));
                  }}
                  data-testid="onboarding-savings-target-input"
                  placeholder={savingsPlaceholder}
                  className="font-mono text-sm tabular-nums"
                />
              </div>
            </div>

            {/* Live Preview of First `HÔM NAY CÓ THỂ TIÊU` Number */}
            <div
              data-testid="onboarding-sts-preview-card"
              className="rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3.5 space-y-2"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span
                    className={cn(
                      "h-2 w-2 rounded-full",
                      preview.isTight
                        ? "bg-[var(--accent-warn)]"
                        : preview.hasLiquid
                          ? "bg-[var(--accent-safe)]"
                          : "bg-[var(--border-strong)]"
                    )}
                  />
                  <span className="micro-label">
                    {pick("HÔM NAY CÓ THỂ TIÊU", "SAFE TO SPEND TODAY")}
                  </span>
                </div>
                <div className="flex items-center gap-1.5">
                  {preview.isTight && (
                    <Badge variant="warn">
                      {pick("Hơi sát · Điều chỉnh nhé", "Tight · Adjust plan")}
                    </Badge>
                  )}
                  <Badge variant="outline">
                    {pick(`Còn ${preview.daysRemaining} ngày`, `${preview.daysRemaining}d left`)}
                  </Badge>
                </div>
              </div>

              <div className="flex flex-wrap items-baseline gap-2">
                <p
                  data-testid="onboarding-live-sts-preview"
                  className={cn(
                    "money-num text-2xl font-semibold tracking-tight sm:text-3xl",
                    preview.hasLiquid && !preview.isTight
                      ? "text-[var(--fg-primary)]"
                      : "text-[var(--fg-secondary)]"
                  )}
                >
                  {formatMoney(preview.safeDaily, baseCurrency)}
                </p>
                <span className="text-xs text-[var(--fg-muted)]">
                  {pick("/ ngày (dự kiến)", "/ day preview")}
                </span>
              </div>

              <p className="text-[11px] leading-relaxed text-[var(--fg-muted)]">
                {preview.hasLiquid ? (
                  <>
                    <span className="money-num text-[var(--fg-secondary)]">
                      {pick("Đang có", "Available")}{" "}
                      {formatMoney(preview.liquidTotal, baseCurrency, {
                        compact: true,
                      })}
                    </span>
                    {" − "}
                    <span className="money-num">
                      {pick("Hóa đơn", "Bills")}{" "}
                      {formatMoney(preview.bills, baseCurrency, {
                        compact: true,
                      })}
                    </span>
                    {" − "}
                    <span className="money-num">
                      {pick("Tiết kiệm", "Savings")}{" "}
                      {formatMoney(preview.savings, baseCurrency, {
                        compact: true,
                      })}
                    </span>
                  </>
                ) : (
                  pick(
                    "Nhập thử số dư ở trên để xem ngay hạn mức tiêu mỗi ngày — hoặc nhấn Bỏ qua.",
                    "Type any wallet balance above to preview your daily limit — or skip this step."
                  )
                )}
              </p>
            </div>

            {/* Step 2 Navigation Footer */}
            <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--border-hairline)] pt-3">
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() => setStep(1)}
                className="px-2.5 text-xs font-medium"
              >
                <ArrowLeft className="h-3.5 w-3.5" />
                {pick("Quay lại", "Back")}
              </Button>
              <div className="flex items-center gap-2">
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  data-testid="onboarding-skip-step2"
                  onClick={() => {
                    setSkippedStep2(true);
                    setStep(3);
                  }}
                  className="text-xs font-medium"
                >
                  {pick("Bỏ qua", "Skip")}
                </Button>
                <Button
                  type="button"
                  size="sm"
                  data-testid="onboarding-step2-next"
                  onClick={() => {
                    setSkippedStep2(false);
                    setStep(3);
                  }}
                  className="text-xs font-semibold"
                >
                  {pick("Tiếp tục", "Continue")}
                  <ArrowRight className="h-3.5 w-3.5" />
                </Button>
              </div>
            </div>
          </div>
        )}

        {/* STEP 3 — FIRST "AHA!" CAPTURE (10S MOBILE ACTION) */}
        {step === 3 && (
          <div className="space-y-3.5" data-testid="onboarding-step-3">
            {!skippedStep2 && preview.hasLiquid && (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-3.5 py-2.5">
                <div className="flex items-center gap-2">
                  <span className="h-2 w-2 rounded-full bg-[var(--accent-safe)]" />
                  <span className="text-xs font-medium text-[var(--fg-secondary)]">
                    {pick(
                      `Đã sẵn sàng · ${preview.activeWalletsCount} ví`,
                      `Ready · ${preview.activeWalletsCount} ${preview.activeWalletsCount === 1 ? "wallet" : "wallets"}`
                    )}
                  </span>
                </div>
                <span className="money-num text-xs font-semibold text-[var(--fg-primary)]">
                  {formatMoney(preview.safeDaily, baseCurrency)}{" "}
                  {pick("/ ngày", "/ day")}
                </span>
              </div>
            )}

            {/* Prominent CTA 1: Batch Screenshot via vaul Quick Capture Sheet */}
            <button
              type="button"
              disabled={submittingAction !== null}
              onClick={() => void handleFinish("screenshot")}
              data-testid="onboarding-cta-screenshot"
              className="flex min-h-[68px] w-full items-center justify-between gap-3 rounded-[14px] border border-[var(--fg-primary)] bg-[var(--fg-primary)] px-4 py-3.5 text-left text-[var(--bg-canvas)] transition-opacity hover:opacity-92 active:scale-[0.99] disabled:opacity-50"
            >
              <div className="flex min-w-0 items-center gap-3">
                <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full border border-current/20 bg-current/10">
                  <Images className="h-5 w-5" />
                </div>
                <div className="min-w-0">
                  <p className="text-sm font-semibold leading-snug">
                    {submittingAction === "screenshot"
                      ? pick("Đang lưu & mở tải ảnh...", "Saving & opening capture...")
                      : pick(
                          "Chọn 1 ảnh lịch sử PayPay / VCB",
                          "Drop 1 PayPay / VCB History Screenshot"
                        )}
                  </p>
                  <p className="mt-0.5 text-[11px] opacity-80">
                    {pick(
                      "Tự động đọc 8–15 giao dịch chỉ từ 1 tấm ảnh",
                      "Reads 8–15 rows automatically from 1 image"
                    )}
                  </p>
                </div>
              </div>
              <ArrowRight className="h-4 w-4 shrink-0" />
            </button>

            {/* Prominent CTA 2: Hold to Talk (3s Voice) via vaul VoiceCaptureSheet */}
            <button
              type="button"
              disabled={submittingAction !== null}
              onClick={() => void handleFinish("voice")}
              data-testid="onboarding-cta-voice"
              className="flex min-h-[68px] w-full items-center justify-between gap-3 rounded-[14px] border border-[var(--border-strong)] bg-[var(--bg-elevated)] px-4 py-3.5 text-left text-[var(--fg-primary)] transition-colors hover:border-[var(--fg-primary)] active:scale-[0.99] disabled:opacity-50"
            >
              <div className="flex min-w-0 items-center gap-3">
                <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)]">
                  <Mic className="h-5 w-5 text-[var(--fg-primary)]" />
                </div>
                <div className="min-w-0">
                  <p className="text-sm font-semibold leading-snug">
                    {submittingAction === "voice"
                      ? pick("Đang lưu & mở thu âm...", "Saving & opening recorder...")
                      : pick("Giữ để nói (3 giây)", "Hold to Talk (3s Voice)")}
                  </p>
                  <p className="mt-0.5 text-[11px] text-[var(--fg-muted)]">
                    {pick(
                      "Nói tiếng Việt, Nhật hay Anh đều hiểu ngay",
                      "Speak Vietnamese, Japanese, or English naturally"
                    )}
                  </p>
                </div>
              </div>
              <span className="inline-flex shrink-0 items-center gap-1.5 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-2.5 py-1 font-mono text-[10px] text-[var(--fg-secondary)]">
                <span className="h-2 w-2 rounded-full bg-[var(--accent-signal)] animate-signal-dot" />
                00:03
              </span>
            </button>

            {error && (
              <p className="rounded-[12px] border border-[var(--accent-warn)]/40 bg-[var(--accent-warn-soft)] px-3.5 py-2.5 text-xs text-[var(--accent-warn)]">
                {error}
              </p>
            )}

            {/* Step 3 Footer: Back + Subtle "Skip for now" */}
            <div className="flex items-center justify-between gap-2 border-t border-[var(--border-hairline)] pt-3">
              <Button
                type="button"
                variant="ghost"
                size="sm"
                disabled={submittingAction !== null}
                onClick={() => setStep(2)}
                className="px-2.5 text-xs font-medium"
              >
                <ArrowLeft className="h-3.5 w-3.5" />
                {pick("Quay lại", "Back")}
              </Button>
              <button
                type="button"
                disabled={submittingAction !== null}
                onClick={() => void handleFinish("skip")}
                data-testid="onboarding-skip-step3"
                className="inline-flex min-h-[44px] items-center px-3 text-xs font-medium text-[var(--fg-muted)] transition-colors hover:text-[var(--fg-primary)] disabled:opacity-50"
              >
                {submittingAction === "skip"
                  ? pick("Đang lưu...", "Saving...")
                  : pick("Để sau, vào trang chính", "Skip for now")}
              </button>
            </div>
          </div>
        )}
      </div>
    </section>
  );
}
