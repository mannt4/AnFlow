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
import type {
  AccountItem,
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
  alerts: ProactiveAlertItem[];
  baseCurrency: string;
  jpyToVndRate: number;
  onOnboardingCompleted: (
    res: OnboardingResponse,
    nextAction: "screenshot" | "voice" | "skip"
  ) => void;
  onOpenReconcile: () => void;
  onOpenQuickCapture: () => void;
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
  const [filter, setFilter] = useState<FeedFilter>("ALL");

  const showOnboarding =
    !isSandbox &&
    user.settings_json?.onboarding_completed !== true &&
    transactions.length === 0;

  const filteredTx = useMemo(() => {
    return transactions.filter((tx) => {
      if (tx.status === "merged_duplicate") return false;
      if (filter === "JPY") return tx.currency_original === "JPY";
      if (filter === "VND") return tx.currency_original === "VND";
      if (filter === "TRANSFERS") return tx.tx_type === "transfer";
      return true;
    });
  }, [transactions, filter]);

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
        label: formatDateGroupHeader(items[0].occurred_at, user.timezone),
        items,
      });
    }
    return groups;
  }, [filteredTx, user.timezone]);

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
    transactions.length >= 1 &&
    user.gmail_forward_status !== "verified";

  return (
    <div className="space-y-5">
      {/* HERO SAFE-TO-SPEND CARD (Signature .bg-dot-matrix subtle backdrop) */}
      <section
        aria-label="Safe to Spend"
        className="relative overflow-hidden rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-5"
      >
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-0 bg-dot-matrix opacity-[0.06] dark:opacity-[0.09]"
        />

        <div className="relative z-10 space-y-4">
          {/* Header row */}
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <span
                className={cn(
                  "h-2 w-2 rounded-full",
                  needsWalletBalance
                    ? "bg-[var(--border-strong)]"
                    : isTight
                      ? "bg-[var(--accent-warn)]"
                      : "bg-[var(--accent-safe)]"
                )}
              />
              <span className="micro-label">SAFE TO SPEND · TODAY</span>
            </div>
            <div className="flex items-center gap-1.5">
              {needsWalletBalance && (
                <Badge variant="default">NO WALLET YET</Badge>
              )}
              {isTight && <Badge variant="warn">TIGHT · ADJUST PLAN</Badge>}
              <Badge variant="outline">
                {safeToSpend?.days_remaining ?? "--"}D LEFT
              </Badge>
            </div>
          </div>

          {/* Hero Figure */}
          <div className="space-y-1">
            <p
              data-testid="safe-to-spend-daily"
              className="money-num text-4xl font-semibold tracking-tight text-[var(--fg-primary)] sm:text-5xl"
            >
              {safeToSpend
                ? formatMoney(safeDaily, baseCurrency)
                : formatMoney(0, baseCurrency)}
            </p>
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1 font-mono text-xs text-[var(--fg-secondary)]">
              <span className="money-num">
                {formatMoney(safeWeekly, baseCurrency)} / WK
              </span>
              <span className="text-[var(--border-strong)]">·</span>
              <span className="money-num">
                {formatMoney(safeTotal, baseCurrency)} CYCLE HEADROOM
              </span>
            </div>
          </div>

          {/* Calm Breakdown Bar (Zero scary red) */}
          <div className="space-y-2.5 pt-1">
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
                <p className="micro-label truncate">LIQUID</p>
                <p className="money-num mt-0.5 text-xs font-medium text-[var(--fg-primary)]">
                  {formatMoney(liquid, baseCurrency, { compact: true })}
                </p>
              </div>
              <div className="min-w-0">
                <p className="micro-label truncate">− UPCOMING</p>
                <p className="money-num mt-0.5 text-xs font-medium text-[var(--fg-secondary)]">
                  {formatMoney(upcoming, baseCurrency, { compact: true })}
                </p>
              </div>
              <div className="min-w-0">
                <p className="micro-label truncate">− SAVINGS</p>
                <p className="money-num mt-0.5 text-xs font-medium text-[var(--fg-secondary)]">
                  {formatMoney(savings, baseCurrency, { compact: true })}
                </p>
              </div>
            </div>
          </div>

          {/* Footer FX rate + Single clean Reconcile Balance pill */}
          <div className="flex items-center justify-between gap-2 border-t border-[var(--border-hairline)] pt-3.5">
            <span className="money-num text-[10px] uppercase tracking-[0.1em] text-[var(--fg-muted)]">
              1 JPY = {jpyToVndRate.toFixed(1)} VND
            </span>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={onOpenReconcile}
              data-testid="reconcile-balance-btn"
              className="px-3 font-mono text-[10px] uppercase tracking-[0.1em]"
            >
              <Scale className="h-3.5 w-3.5" />
              Reconcile Balance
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

      {/* Optional compact Proactive Ghost Subscription strip */}
      {primaryAlert && (
        <div className="flex items-center justify-between gap-3 rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-4 py-3">
          <div className="flex min-w-0 items-start gap-2.5">
            <span className="mt-1.5 h-2 w-2 shrink-0 rounded-full bg-[var(--accent-warn)]" />
            <div className="min-w-0">
              <p className="truncate text-xs font-medium text-[var(--fg-primary)]">
                {primaryAlert.title}
              </p>
              <button
                type="button"
                onClick={() =>
                  onJumpToAnalyst("Có subscription nào sắp tự trừ tiền không?")
                }
                className="mt-0.5 inline-flex items-center gap-1 font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--accent-safe)] hover:underline"
              >
                <Sparkles className="h-3 w-3" />
                INSPECT IN ANALYST
              </button>
            </div>
          </div>
          <button
            type="button"
            aria-label="Dismiss alert"
            onClick={() => onDismissAlert(primaryAlert.id)}
            className="flex min-h-[44px] min-w-[44px] shrink-0 items-center justify-center rounded-full text-[var(--fg-muted)] hover:bg-[var(--bg-subtle)] hover:text-[var(--fg-primary)]"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      )}

      {/* MULTI-CURRENCY TRANSACTION FEED */}
      <section aria-label="Transaction Feed" className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-mono uppercase tracking-[0.12em] text-[var(--fg-primary)]">
            ACTIVITY · {filteredTx.length}
          </h2>
          {transactions.length > 0 && (
            <div className="flex items-center gap-1.5 overflow-x-auto no-scrollbar">
              {(["ALL", "JPY", "VND", "TRANSFERS"] as FeedFilter[]).map((f) => (
                <button
                  key={f}
                  type="button"
                  onClick={() => setFilter(f)}
                  className={cn(
                    "min-h-[44px] rounded-full border px-3 font-mono text-[10px] uppercase tracking-[0.12em] transition-colors",
                    filter === f
                      ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                      : "border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-secondary)] hover:border-[var(--border-strong)]"
                  )}
                >
                  {f}
                </button>
              ))}
            </div>
          )}
        </div>

        {/* Clean flat container with hairline dividers — NO nested card-in-card clutter */}
        <div className="overflow-hidden rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)]">
          {transactions.length === 0 ? (
            <div
              data-testid="flow-empty-feed-cta"
              className="px-5 py-8 text-center space-y-3.5"
            >
              <div className="space-y-1">
                <p className="font-mono text-xs uppercase tracking-[0.14em] text-[var(--fg-primary)]">
                  READY FOR YOUR FIRST CAPTURE
                </p>
                <p className="text-xs leading-relaxed text-[var(--fg-secondary)]">
                  Drop a PayPay / VCB history screenshot or hold to talk for 3s to start your feed.
                </p>
              </div>
              <div className="flex flex-wrap items-center justify-center gap-2">
                <Button
                  type="button"
                  size="sm"
                  onClick={onOpenQuickCapture}
                  className="font-mono text-[11px] uppercase tracking-[0.1em]"
                >
                  <Images className="h-3.5 w-3.5" />
                  Drop Screenshot
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={onOpenVoiceSheet}
                  className="font-mono text-[11px] uppercase tracking-[0.1em]"
                >
                  <Mic className="h-3.5 w-3.5" />
                  3s Voice
                </Button>
              </div>
            </div>
          ) : groupedByDate.length === 0 ? (
            <div className="px-5 py-10 text-center">
              <p className="font-mono text-xs uppercase tracking-[0.12em] text-[var(--fg-muted)]">
                NO TRANSACTIONS MATCH THIS FILTER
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
                              {tx.merchant_normalized || tx.merchant_raw_sanitized}
                            </p>
                            <div className="mt-1 flex flex-wrap items-center gap-1.5">
                              <span className="font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--fg-muted)]">
                                {formatChannelTag(tx.source_channel)} ·{" "}
                                {formatTimeShort(tx.occurred_at, user.timezone)}
                              </span>
                              {mergedCount >= 2 && (
                                <span className="inline-flex items-center gap-1 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-subtle)] px-1.5 py-0.5 font-mono text-[9px] uppercase tracking-[0.1em] text-[var(--fg-secondary)]">
                                  <Layers className="h-2.5 w-2.5" />
                                  {mergedCount} MERGED
                                </span>
                              )}
                              {isTransfer && (
                                <span className="inline-flex items-center gap-1 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-subtle)] px-1.5 py-0.5 font-mono text-[9px] uppercase tracking-[0.1em] text-[var(--fg-secondary)]">
                                  {String(
                                    tx.metadata_json?.transfer_pair_label ?? "TRANSFER"
                                  )}
                                </span>
                              )}
                              {needsReview && (
                                <span className="inline-flex items-center rounded-full border border-[var(--accent-warn)]/30 bg-[var(--accent-warn-soft)] px-1.5 py-0.5 font-mono text-[9px] uppercase tracking-[0.1em] text-[var(--accent-warn)]">
                                  REVIEW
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
                            {isIncome
                              ? formatMoney(tx.amount_original, tx.currency_original, {
                                  signed: true,
                                })
                              : isAdjustment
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
