"use client";

import React, { useMemo, useState } from "react";
import {
  ArrowLeftRight,
  Briefcase,
  CircleHelp,
  Home,
  HeartPulse,
  Images,
  Layers,
  Mic,
  PenLine,
  Repeat,
  Scale,
  ShoppingBag,
  ShoppingBasket,
  Sparkles,
  Store,
  Train,
  Users,
  Utensils,
  X,
  Zap,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { QuickOnboardingCard } from "@/components/onboarding/QuickOnboardingCard";
import { PwaInstallBanner } from "@/components/onboarding/PwaInstallBanner";
import { AutoForwardNudgeCard } from "@/components/onboarding/AutoForwardNudgeCard";
import {
  convertCurrencyDisplay,
  formatChannelTag,
  formatDateGroupHeader,
  formatMoney,
  formatTimeShort,
  getLocalDateKey,
  toNumeric,
} from "@/lib/format";
import {
  localizeMerchantName,
  resolveCategoryLabel,
  useI18n,
} from "@/lib/i18n";
import type {
  AccountItem,
  CategoryItem,
  OnboardingResponse,
  ProactiveAlertItem,
  SafeToSpendResult,
  TransactionItem,
  UserProfile,
} from "@/lib/types";
import { cn } from "@/lib/utils";

interface FlowScreenProps {
  token: string;
  user: UserProfile;
  isSandbox: boolean;
  safeToSpend: SafeToSpendResult | null;
  transactions: TransactionItem[];
  accounts: AccountItem[];
  categories: CategoryItem[];
  alerts: ProactiveAlertItem[];
  baseCurrency: string;
  jpyToVndRate: number;
  onOnboardingCompleted: (
    res: OnboardingResponse,
    nextAction: "screenshot" | "voice" | "skip"
  ) => void;
  onOpenReconcile: () => void;
  onOpenQuickCapture: (focus?: "screenshot" | "text") => void;
  onOpenVoiceSheet: () => void;
  onOpenAutoForward: () => void;
  onSelectTransaction: (tx: TransactionItem) => void;
  onDismissAlert: (alertId: string) => void;
  onJumpToAnalyst: (question?: string) => void;
  onToast: (text: string, tone?: "safe" | "neutral" | "warn") => void;
}

function CategoryIcon({ slug }: { slug: string | null }) {
  const cls = "h-4 w-4 text-[var(--fg-secondary)]";
  switch (slug) {
    case "food_dining":
      return <Utensils className={cls} />;
    case "groceries":
      return <ShoppingBasket className={cls} />;
    case "convenience_store":
      return <Store className={cls} />;
    case "transport":
      return <Train className={cls} />;
    case "housing_rent":
      return <Home className={cls} />;
    case "utilities":
      return <Zap className={cls} />;
    case "shopping":
      return <ShoppingBag className={cls} />;
    case "health_medical":
      return <HeartPulse className={cls} />;
    case "subscriptions":
      return <Repeat className={cls} />;
    case "family_support":
      return <Users className={cls} />;
    case "salary":
    case "freelance_bonus":
      return <Briefcase className={cls} />;
    case "internal_transfer":
    case "card_repayment":
      return <ArrowLeftRight className={cls} />;
    case "balance_adjustment":
      return <Scale className={cls} />;
    default:
      return <CircleHelp className={cls} />;
  }
}

type FeedFilter = "ALL" | "JPY" | "VND" | "TRANSFERS";

export function FlowScreen({
  token,
  user,
  isSandbox,
  safeToSpend,
  transactions,
  accounts,
  categories,
  alerts,
  baseCurrency,
  jpyToVndRate,
  onOnboardingCompleted,
  onOpenReconcile,
  onOpenQuickCapture,
  onOpenVoiceSheet,
  onOpenAutoForward,
  onSelectTransaction,
  onDismissAlert,
  onJumpToAnalyst,
  onToast,
}: FlowScreenProps) {
  const { lang, pick } = useI18n();
  const [filter, setFilter] = useState<FeedFilter>("ALL");

  const showOnboarding =
    !isSandbox &&
    user.settings_json?.onboarding_completed !== true &&
    transactions.length === 0;

  const visibleTransactions = useMemo(
    () => transactions.filter((tx) => tx.status !== "merged_duplicate"),
    [transactions]
  );

  const filteredTx = useMemo(() => {
    return visibleTransactions.filter((tx) => {
      if (filter === "JPY") return tx.currency_original === "JPY";
      if (filter === "VND") return tx.currency_original === "VND";
      if (filter === "TRANSFERS") return tx.tx_type === "transfer";
      return true;
    });
  }, [visibleTransactions, filter]);

  const groupedByDate = useMemo(() => {
    const groups: Array<{ dateKey: string; label: string; items: TransactionItem[] }> = [];
    const map = new Map<string, TransactionItem[]>();

    for (const tx of filteredTx) {
      const key = getLocalDateKey(tx.occurred_at, user.timezone);
      const list = map.get(key) ?? [];
      list.push(tx);
      map.set(key, list);
    }

    for (const [dateKey, items] of map.entries()) {
      groups.push({
        dateKey,
        label: formatDateGroupHeader(items[0].occurred_at, user.timezone, lang),
        items,
      });
    }
    return groups;
  }, [filteredTx, user.timezone, lang]);

  const liquid = toNumeric(safeToSpend?.liquid_balance_base);
  const upcoming = toNumeric(safeToSpend?.upcoming_obligations_base);
  const savings = toNumeric(safeToSpend?.monthly_savings_target_base);
  const safeTotal = toNumeric(safeToSpend?.safe_to_spend_total);
  const safeDaily = toNumeric(safeToSpend?.safe_to_spend_daily);
  const safeWeekly = toNumeric(safeToSpend?.safe_to_spend_weekly);
  const needsWalletBalance =
    accounts.length === 0 && liquid === 0 && upcoming === 0 && savings === 0;
  const isTight = !needsWalletBalance && safeTotal <= 0;

  const denom = Math.max(liquid, upcoming + savings + Math.max(safeTotal, 0), 1);
  const safePct = Math.max(0, Math.min(100, (Math.max(safeTotal, 0) / denom) * 100));
  const upcomingPct = Math.max(0, Math.min(100 - safePct, (upcoming / denom) * 100));
  const savingsPct = Math.max(0, Math.min(100 - safePct - upcomingPct, (savings / denom) * 100));

  const primaryAlert = alerts[0] ?? null;

  const formatAlertTitle = (alert: ProactiveAlertItem): string => {
    if (alert.alert_type === "ghost_subscription") {
      const merch = String(alert.payload_json?.merchant ?? "").trim();
      const amt = alert.payload_json?.amount as string | number | undefined;
      const ccy = String(alert.payload_json?.currency ?? "JPY");
      const days = alert.payload_json?.days_until_due;
      if (merch && amt !== undefined) {
        const prettyMerch = merch
          .toLowerCase()
          .replace(/\b\w/g, (ch) => ch.toUpperCase());
        const amtStr = formatMoney(amt, ccy);
        if (typeof days === "number") {
          return pick(
            `Sắp trừ (${days} ngày): ${prettyMerch} · ${amtStr}`,
            `Due in ${days}d: ${prettyMerch} · ${amtStr}`
          );
        }
        return pick(
          `Sắp trừ: ${prettyMerch} · ${amtStr}`,
          `Upcoming: ${prettyMerch} · ${amtStr}`
        );
      }
    }
    return alert.title;
  };

  if (showOnboarding) {
    return (
      <div className="space-y-5">
        <QuickOnboardingCard
          token={token}
          initialBaseCurrency={baseCurrency}
          jpyToVndRate={jpyToVndRate}
          onCompleted={onOnboardingCompleted}
          onToast={onToast}
        />
      </div>
    );
  }

  const showPwaHint = !isSandbox;
  const showAutoForwardNudge =
    !isSandbox &&
    visibleTransactions.length >= 1 &&
    user.gmail_forward_status !== "verified";

  const filterLabels: Record<FeedFilter, string> = {
    ALL: pick("Tất cả", "All"),
    JPY: "JPY",
    VND: "VND",
    TRANSFERS: pick("Chuyển khoản", "Transfers"),
  };

  return (
    <div className="space-y-5">
      {/* HERO SAFE-TO-SPEND CARD (Signature .bg-dot-matrix subtle backdrop) */}
      <section
        aria-label={pick("Hôm nay có thể tiêu", "Safe to Spend")}
        className="relative overflow-hidden rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-5"
      >
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-0 bg-dot-matrix opacity-[0.06] dark:opacity-[0.09]"
        />

        <div className="relative z-10 space-y-4">
          {/* Header row */}
          <div className="flex items-center justify-between gap-2">
            <div className="flex min-w-0 items-center gap-2">
              <span
                className={cn(
                  "h-2 w-2 shrink-0 rounded-full",
                  needsWalletBalance
                    ? "bg-[var(--border-strong)]"
                    : isTight
                      ? "bg-[var(--accent-warn)]"
                      : "bg-[var(--accent-safe)]"
                )}
              />
              <span className="micro-label truncate">
                {pick("HÔM NAY CÓ THỂ TIÊU", "SAFE TO SPEND TODAY")}
              </span>
            </div>
            <div className="flex shrink-0 items-center gap-1.5">
              {needsWalletBalance && (
                <Badge variant="default">
                  {pick("Chưa có ví", "No wallet yet")}
                </Badge>
              )}
              {isTight && (
                <Badge variant="warn">
                  {pick("Hơi sát", "Tight")}
                </Badge>
              )}
              <Badge variant="outline">
                {safeToSpend?.days_remaining !== undefined
                  ? pick(
                      `Còn ${safeToSpend.days_remaining} ngày`,
                      `${safeToSpend.days_remaining}d left`
                    )
                  : "--"}
              </Badge>
            </div>
          </div>

          {/* Hero Figure + Beginner Caption */}
          <div className="space-y-1.5">
            <p
              data-testid="safe-to-spend-daily"
              className="money-num text-4xl font-semibold tracking-tight text-[var(--fg-primary)] sm:text-5xl"
            >
              {safeToSpend
                ? formatMoney(safeDaily, baseCurrency)
                : formatMoney(0, baseCurrency)}
            </p>
            <p className="text-xs text-[var(--fg-muted)]">
              {pick(
                "Tiền đang có − Hóa đơn sắp tới − Tiết kiệm",
                "Available money − Upcoming bills − Savings goal"
              )}
            </p>
            <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1 pt-0.5 text-xs text-[var(--fg-secondary)]">
              <span className="money-num">
                {formatMoney(safeWeekly, baseCurrency)}
                {pick("/tuần", "/wk")}
              </span>
              <span className="text-[var(--border-strong)]">·</span>
              <span className="inline-flex items-baseline gap-1">
                <span className="money-num font-medium text-[var(--fg-primary)]">
                  {formatMoney(safeTotal, baseCurrency)}
                </span>
                <span>{pick("còn lại tháng này", "left this month")}</span>
              </span>
            </div>
          </div>

          {/* Calm Breakdown Bar (Zero scary red) */}
          <div className="space-y-2.5 pt-0.5">
            <div className="flex h-2 w-full overflow-hidden rounded-full bg-[var(--bg-subtle)]">
              <div
                style={{ width: `${safePct}%` }}
                className="h-full bg-[var(--accent-safe)] transition-all duration-300"
              />
              <div
                style={{ width: `${upcomingPct}%` }}
                className="h-full bg-[var(--fg-secondary)] opacity-60 transition-all duration-300"
              />
              <div
                style={{ width: `${savingsPct}%` }}
                className="h-full bg-[var(--border-strong)] transition-all duration-300"
              />
            </div>

            <div className="grid grid-cols-3 gap-2">
              <div className="min-w-0">
                <p className="truncate text-[11px] font-medium text-[var(--fg-muted)]">
                  {pick("Đang có", "Available")}
                </p>
                <p className="money-num mt-0.5 text-xs font-semibold text-[var(--fg-primary)]">
                  {formatMoney(liquid, baseCurrency, { compact: true })}
                </p>
              </div>
              <div className="min-w-0">
                <p className="truncate text-[11px] font-medium text-[var(--fg-muted)]">
                  {pick("Hóa đơn tới", "Upcoming bills")}
                </p>
                <p className="money-num mt-0.5 text-xs font-medium text-[var(--fg-secondary)]">
                  {formatMoney(upcoming, baseCurrency, { compact: true })}
                </p>
              </div>
              <div className="min-w-0">
                <p className="truncate text-[11px] font-medium text-[var(--fg-muted)]">
                  {pick("Tiết kiệm", "Savings goal")}
                </p>
                <p className="money-num mt-0.5 text-xs font-medium text-[var(--fg-secondary)]">
                  {formatMoney(savings, baseCurrency, { compact: true })}
                </p>
              </div>
            </div>
          </div>

          {/* Footer FX rate + Single clean Update Balance button */}
          <div className="flex items-center justify-between gap-2 border-t border-[var(--border-hairline)] pt-3.5">
            <span className="money-num text-[11px] text-[var(--fg-muted)]">
              1 JPY = {jpyToVndRate.toFixed(1)} VND
            </span>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={onOpenReconcile}
              data-testid="reconcile-balance-btn"
              className="px-3.5 text-xs font-medium"
            >
              <Scale className="h-3.5 w-3.5" />
              {pick("Cập nhật số dư", "Update balance")}
            </Button>
          </div>
        </div>
      </section>

      {/* Post-Onboarding Dismissible PWA Install Hint Banner */}
      {showPwaHint && <PwaInstallBanner />}

      {/* Progressive Auto-Forward Nudge (ONLY after >= 1 transaction logged, never Day 1) */}
      {showAutoForwardNudge && (
        <AutoForwardNudgeCard
          userId={user.id}
          onOpenAutoForward={onOpenAutoForward}
        />
      )}

      {/* Compact Proactive Renewal Banner (no awkward wrapping on 390px) */}
      {primaryAlert && (
        <div
          data-testid="proactive-renewal-banner"
          className="flex items-center justify-between gap-2.5 rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3.5 py-2.5"
        >
          <div className="flex min-w-0 flex-1 items-start gap-2.5">
            <span className="mt-1.5 h-2 w-2 shrink-0 rounded-full bg-[var(--accent-warn)]" />
            <div className="min-w-0 flex-1">
              <p className="truncate text-xs font-medium leading-snug text-[var(--fg-primary)]">
                {formatAlertTitle(primaryAlert)}
              </p>
              <button
                type="button"
                onClick={() =>
                  onJumpToAnalyst(
                    pick(
                      "Có gói đăng ký nào sắp tự trừ tiền không?",
                      "Do I have any recurring subscriptions coming up?"
                    )
                  )
                }
                className="mt-1 inline-flex items-center gap-1 text-[11px] font-semibold text-[var(--accent-safe)] hover:underline"
              >
                <Sparkles className="h-3 w-3 shrink-0" />
                <span>{pick("Kiểm tra với Trợ lý AI", "Check with Analyst")}</span>
              </button>
            </div>
          </div>
          <button
            type="button"
            aria-label={pick("Ẩn thông báo", "Dismiss alert")}
            onClick={() => onDismissAlert(primaryAlert.id)}
            className="flex min-h-[44px] min-w-[44px] shrink-0 items-center justify-center rounded-full text-[var(--fg-muted)] hover:bg-[var(--bg-subtle)] hover:text-[var(--fg-primary)]"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      )}

      {/* MULTI-CURRENCY TRANSACTION FEED */}
      <section aria-label={pick("Lịch sử giao dịch", "Transaction Feed")} className="space-y-3">
        <div className="space-y-2">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-xs font-mono font-semibold uppercase tracking-[0.12em] text-[var(--fg-primary)]">
              {pick(`GIAO DỊCH · ${filteredTx.length}`, `ACTIVITY · ${filteredTx.length}`)}
            </h2>
          </div>

          {visibleTransactions.length > 0 && (
            <div className="flex items-center gap-1.5 overflow-x-auto pb-0.5 no-scrollbar">
              {(["ALL", "JPY", "VND", "TRANSFERS"] as FeedFilter[]).map((f) => (
                <button
                  key={f}
                  type="button"
                  onClick={() => setFilter(f)}
                  className={cn(
                    "min-h-[44px] shrink-0 rounded-full border px-3.5 text-xs font-medium transition-colors",
                    filter === f
                      ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                      : "border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-secondary)] hover:border-[var(--border-strong)]"
                  )}
                >
                  {filterLabels[f]}
                </button>
              ))}
            </div>
          )}
        </div>

        {/* Clean flat container with hairline dividers — NO nested card-in-card clutter */}
        <div className="overflow-hidden rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)]">
          {visibleTransactions.length === 0 ? (
            <div
              data-testid="flow-empty-feed-cta"
              className="px-5 py-7 text-center space-y-4"
            >
              <div className="space-y-1.5">
                <p className="text-sm font-semibold text-[var(--fg-primary)]">
                  {pick("Bắt đầu ghi khoản chi đầu tiên", "Log your first expense")}
                </p>
                <p className="text-xs leading-relaxed text-[var(--fg-secondary)]">
                  {pick(
                    "Gõ nhanh 1 khoản chi đơn giản, chụp ảnh lịch sử PayPay/VCB, hoặc nói 3 giây — AnFlow tự tách số tiền và phân loại giúp bạn.",
                    "Type a simple expense, drop a PayPay/VCB history screenshot, or speak for 3 seconds — AnFlow handles the rest."
                  )}
                </p>
              </div>
              <div className="flex flex-col gap-2">
                <Button
                  type="button"
                  size="default"
                  onClick={() => onOpenQuickCapture("text")}
                  data-testid="empty-flow-quick-add-btn"
                  className="w-full text-xs font-semibold"
                >
                  <PenLine className="h-4 w-4" />
                  {pick("+ Ghi 1 khoản chi", "+ Log an expense")}
                </Button>
                <div className="grid grid-cols-2 gap-2">
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={() => onOpenQuickCapture("screenshot")}
                    className="w-full text-xs font-medium"
                  >
                    <Images className="h-3.5 w-3.5" />
                    {pick("Chụp ảnh lịch sử", "History screenshot")}
                  </Button>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={onOpenVoiceSheet}
                    className="w-full text-xs font-medium"
                  >
                    <Mic className="h-3.5 w-3.5" />
                    {pick("Nói 3 giây", "3s Voice")}
                  </Button>
                </div>
              </div>
            </div>
          ) : groupedByDate.length === 0 ? (
            <div className="px-5 py-10 text-center">
              <p className="text-xs font-medium text-[var(--fg-muted)]">
                {pick("Không có giao dịch nào trong bộ lọc này", "No transactions match this filter")}
              </p>
            </div>
          ) : (
            groupedByDate.map((group) => (
              <div key={group.dateKey}>
                <div className="border-b border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-4 py-2">
                  <span className="micro-label">{group.label}</span>
                </div>
                <div>
                  {group.items.map((tx) => {
                    const mergedCount = Number(tx.metadata_json?.merged_count ?? 0);
                    const isTransfer = tx.tx_type === "transfer";
                    const isIncome = tx.tx_type === "income" || tx.tx_type === "refund";
                    const isAdjustment = tx.tx_type === "adjustment";
                    const needsReview = tx.status === "needs_review";
                    const showConverted =
                      tx.currency_original.toUpperCase() !== baseCurrency.toUpperCase();
                    const convertedVal = showConverted
                      ? convertCurrencyDisplay(
                          tx.amount_original,
                          tx.currency_original,
                          baseCurrency,
                          jpyToVndRate
                        )
                      : 0;
                    const merchantLabel = localizeMerchantName(
                      tx.merchant_normalized || tx.merchant_raw_sanitized,
                      tx.tx_type,
                      lang
                    );
                    const catLabel = resolveCategoryLabel(
                      tx.category_slug,
                      lang,
                      categories
                    );

                    return (
                      <button
                        key={tx.id}
                        type="button"
                        onClick={() => onSelectTransaction(tx)}
                        className="flex min-h-[68px] w-full items-center justify-between gap-3 border-b border-[var(--border-hairline)] px-4 py-3 text-left transition-colors last:border-b-0 hover:bg-[var(--bg-elevated)] active:bg-[var(--bg-subtle)]"
                      >
                        <div className="flex min-w-0 items-center gap-3">
                          <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-elevated)]">
                            <CategoryIcon slug={tx.category_slug} />
                          </div>
                          <div className="min-w-0">
                            <p className="truncate text-[15px] font-medium leading-snug text-[var(--fg-primary)]">
                              {merchantLabel}
                            </p>
                            <div className="mt-1 flex flex-wrap items-center gap-1.5">
                              <span className="text-[11px] text-[var(--fg-muted)]">
                                {catLabel} · {formatChannelTag(tx.source_channel, lang)} ·{" "}
                                <span className="font-mono tabular-nums">
                                  {formatTimeShort(tx.occurred_at, user.timezone)}
                                </span>
                              </span>
                              {mergedCount >= 2 && (
                                <span className="inline-flex items-center gap-1 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-subtle)] px-1.5 py-0.5 text-[10px] font-medium text-[var(--fg-secondary)]">
                                  <Layers className="h-2.5 w-2.5" />
                                  {pick(`${mergedCount} gộp`, `${mergedCount} merged`)}
                                </span>
                              )}
                              {isTransfer && (
                                <span className="inline-flex items-center gap-1 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-subtle)] px-1.5 py-0.5 text-[10px] font-medium text-[var(--fg-secondary)]">
                                  {pick("Chuyển khoản", "Transfer")}
                                </span>
                              )}
                              {needsReview && (
                                <span className="inline-flex items-center rounded-full border border-[var(--accent-warn)]/30 bg-[var(--accent-warn-soft)] px-1.5 py-0.5 text-[10px] font-medium text-[var(--accent-warn)]">
                                  {pick("Cần xác nhận", "Needs check")}
                                </span>
                              )}
                            </div>
                          </div>
                        </div>

                        <div className="shrink-0 text-right">
                          <p
                            className={cn(
                              "money-num text-[15px] font-medium",
                              isIncome
                                ? "text-[var(--accent-safe)]"
                                : isTransfer || isAdjustment
                                  ? "text-[var(--fg-secondary)]"
                                  : "text-[var(--fg-primary)]"
                            )}
                          >
                            {isIncome || isAdjustment
                              ? formatMoney(tx.amount_original, tx.currency_original, {
                                  signed: true,
                                })
                              : formatMoney(tx.amount_original, tx.currency_original)}
                          </p>
                          {showConverted && (
                            <p className="money-num mt-0.5 text-xs text-[var(--fg-muted)]">
                              ≈ {formatMoney(convertedVal, baseCurrency)}
                            </p>
                          )}
                        </div>
                      </button>
                    );
                  })}
                </div>
              </div>
            ))
          )}
        </div>
      </section>
    </div>
  );
}
