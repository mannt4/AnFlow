"use client";

import React, { useMemo, useState } from "react";
import {
  AlertCircle,
  ArrowLeftRight,
  Briefcase,
  ChevronDown,
  ChevronUp,
  CircleHelp,
  Home,
  HeartPulse,
  Images,
  Layers,
  Mic,
  PenLine,
  Plane,
  Repeat,
  Scale,
  ShoppingBag,
  ShoppingBasket,
  Sparkles,
  Store,
  Train,
  TrendingUp,
  Users,
  Utensils,
  X,
  Zap,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { QuickOnboardingCard } from "@/components/onboarding/QuickOnboardingCard";
import { OnboardingChecklistCard } from "@/components/onboarding/OnboardingChecklistCard";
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
  localizeAccountType,
  localizeMerchantName,
  localizeUsageMode,
  resolveCategoryLabel,
  useI18n,
} from "@/lib/i18n";
import type {
  AccountItem,
  AuthTokenResponse,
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
  hasPostOnboardingCapture: boolean;
  onOnboardingCompleted: (res: OnboardingResponse) => void;
  onSwitchExistingAccount: (auth: AuthTokenResponse, importedCount: number) => void;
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
  hasPostOnboardingCapture,
  onOnboardingCompleted,
  onSwitchExistingAccount,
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
  const [showQuietOccasional, setShowQuietOccasional] = useState(false);

  const showOnboarding =
    !isSandbox &&
    user.settings_json?.onboarding_completed !== true &&
    transactions.length === 0;

  const visibleTransactions = useMemo(
    () => transactions.filter((tx) => tx.status !== "merged_duplicate"),
    [transactions]
  );

  // Separate daily/active accounts from quiet `occasional_trip` accounts (e.g., TPBank while in JP)
  const walletGroups = useMemo(() => {
    const cycleStart = safeToSpend?.cycle_start_date;
    const cycleEnd = safeToSpend?.cycle_end_date;
    const activeAccountIdsInCycle = new Set<string>();
    const activeCurrenciesInCycle = new Set<string>();

    for (const tx of visibleTransactions) {
      const localDay = getLocalDateKey(tx.occurred_at, user.timezone);
      const inCycle =
        (!cycleStart || localDay >= cycleStart) && (!cycleEnd || localDay <= cycleEnd);
      if (inCycle) {
        if (tx.account_id) activeAccountIdsInCycle.add(tx.account_id);
        activeCurrenciesInCycle.add(tx.currency_original.toUpperCase());
      }
    }

    const accountModesSetting =
      (user.settings_json?.account_modes as Record<string, string> | undefined) ?? {};

    const primaryAccounts: AccountItem[] = [];
    const quietOccasionalAccounts: AccountItem[] = [];
    const savingsAccounts: AccountItem[] = [];

    for (const acct of accounts) {
      const mode = acct.usage_mode || accountModesSetting[acct.id] || "daily";
      if (mode === "savings_investment") {
        savingsAccounts.push(acct);
        continue;
      }
      if (mode === "occasional_trip") {
        const hasCycleActivity =
          activeAccountIdsInCycle.has(acct.id) ||
          (acct.currency.toUpperCase() !== baseCurrency.toUpperCase() &&
            activeCurrenciesInCycle.has(acct.currency.toUpperCase()));
        if (hasCycleActivity) {
          primaryAccounts.push(acct);
        } else {
          quietOccasionalAccounts.push(acct);
        }
        continue;
      }
      primaryAccounts.push(acct);
    }

    return { primaryAccounts, quietOccasionalAccounts, savingsAccounts };
  }, [accounts, visibleTransactions, safeToSpend, user.timezone, user.settings_json, baseCurrency]);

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

  const isPaycheckCycle = safeToSpend?.budget_mode === "paycheck_cycle";
  const monthlyIncome = toNumeric(safeToSpend?.monthly_income_base);
  const liquid = toNumeric(safeToSpend?.liquid_balance_base);
  const fixedBills = toNumeric(
    safeToSpend?.total_cycle_fixed_obligations_base ?? safeToSpend?.upcoming_obligations_base
  );
  const upcoming = toNumeric(safeToSpend?.upcoming_obligations_base);
  const savings = toNumeric(safeToSpend?.monthly_savings_target_base);
  const cycleVarSpent = toNumeric(safeToSpend?.cycle_variable_spent_base);
  const safeTotal = toNumeric(safeToSpend?.safe_to_spend_total);
  const safeDaily = toNumeric(safeToSpend?.safe_to_spend_daily);
  const safeWeekly = toNumeric(safeToSpend?.safe_to_spend_weekly);
  const cashBufferWarning = Boolean(safeToSpend?.cash_buffer_warning);
  const needsWalletBalance =
    !isPaycheckCycle &&
    accounts.length === 0 &&
    liquid === 0 &&
    upcoming === 0 &&
    savings === 0;
  const isTight = !needsWalletBalance && safeTotal <= 0;

  const denom = isPaycheckCycle
    ? Math.max(monthlyIncome, fixedBills + savings + cycleVarSpent + Math.max(safeTotal, 0), 1)
    : Math.max(liquid, upcoming + savings + Math.max(safeTotal, 0), 1);
  const safePct = Math.max(0, Math.min(100, (Math.max(safeTotal, 0) / denom) * 100));
  const barMidVal = isPaycheckCycle ? fixedBills + cycleVarSpent : upcoming;
  const upcomingPct = Math.max(0, Math.min(100 - safePct, (barMidVal / denom) * 100));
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
          user={user}
          initialBaseCurrency={baseCurrency}
          jpyToVndRate={jpyToVndRate}
          onCompleted={onOnboardingCompleted}
          onSwitchExistingAccount={onSwitchExistingAccount}
          onToast={onToast}
        />
      </div>
    );
  }

  const showPostOnboardingChecklist = !isSandbox;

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
              {isPaycheckCycle
                ? pick(
                    "Thu nhập − Cố định − Tiết kiệm − Đã chi",
                    "Income − Fixed bills − Savings − Spent"
                  )
                : pick(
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
                <span>
                  {isPaycheckCycle
                    ? pick("còn lại chu kỳ này", "left this cycle")
                    : pick("còn lại tháng này", "left this month")}
                </span>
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

            {isPaycheckCycle ? (
              <div
                data-testid="paycheck-cycle-breakdown"
                className="grid grid-cols-2 gap-x-3 gap-y-2 sm:grid-cols-4"
              >
                <div className="min-w-0">
                  <p className="truncate text-[11px] font-medium text-[var(--fg-muted)]">
                    {pick("Thu nhập", "Income")}
                  </p>
                  <p className="money-num mt-0.5 text-xs font-semibold text-[var(--fg-primary)]">
                    {formatMoney(monthlyIncome, baseCurrency, { compact: true })}
                  </p>
                </div>
                <div className="min-w-0">
                  <p className="truncate text-[11px] font-medium text-[var(--fg-muted)]">
                    {pick("Cố định", "Fixed bills")}
                  </p>
                  <p className="money-num mt-0.5 text-xs font-medium text-[var(--fg-secondary)]">
                    {formatMoney(fixedBills, baseCurrency, { compact: true })}
                  </p>
                </div>
                <div className="min-w-0">
                  <p className="truncate text-[11px] font-medium text-[var(--fg-muted)]">
                    {pick("Tiết kiệm", "Savings")}
                  </p>
                  <p className="money-num mt-0.5 text-xs font-medium text-[var(--fg-secondary)]">
                    {formatMoney(savings, baseCurrency, { compact: true })}
                  </p>
                </div>
                <div className="min-w-0">
                  <p className="truncate text-[11px] font-medium text-[var(--fg-muted)]">
                    {pick("Đã chi", "Spent")}
                  </p>
                  <p className="money-num mt-0.5 text-xs font-medium text-[var(--fg-secondary)]">
                    {formatMoney(cycleVarSpent, baseCurrency, { compact: true })}
                  </p>
                </div>
              </div>
            ) : (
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
            )}

            {/* Calm Amber Cash Buffer Notice (never scary red) */}
            {cashBufferWarning && (
              <div
                data-testid="cash-buffer-warning"
                className="flex items-start gap-2 rounded-[10px] border border-[var(--accent-warn)]/35 bg-[var(--accent-warn-soft)] px-3 py-2 text-[11px] leading-relaxed text-[var(--accent-warn)]"
              >
                <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                <span>
                  {pick(
                    `Số dư ví hiện tại (${formatMoney(liquid, baseCurrency)}) đang thấp hơn hạn mức chu kỳ — hãy kiểm tra số dư ví khi cần nhé.`,
                    `Tracked wallet balance (${formatMoney(liquid, baseCurrency)}) is below your cycle limit — check wallet balances if needed.`
                  )}
                </span>
              </div>
            )}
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

      {/* Unified 1-Tap Dismissible Post-Onboarding Checklist */}
      {showPostOnboardingChecklist && (
        <OnboardingChecklistCard
          user={user}
          accounts={accounts}
          hasPostOnboardingCapture={hasPostOnboardingCapture}
          onOpenQuickCapture={() => onOpenQuickCapture("text")}
          onOpenAutoForward={onOpenAutoForward}
        />
      )}

      {/* Calm Accounts Strip with 1-Tap Collapsible `occasional_trip` Secondary Wallets */}
      {(walletGroups.quietOccasionalAccounts.length > 0 ||
        walletGroups.savingsAccounts.length > 0) && (
        <section
          aria-label={pick("Tài khoản & Ví", "Wallets & Accounts")}
          data-testid="flow-wallets-section"
          className="space-y-2"
        >
          {walletGroups.primaryAccounts.length > 0 && (
            <div className="flex items-center gap-2 overflow-x-auto pb-0.5 no-scrollbar">
              {walletGroups.primaryAccounts.map((acct) => (
                <div
                  key={acct.id}
                  className="inline-flex min-h-[44px] shrink-0 items-center gap-2 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3 py-1.5 text-xs"
                >
                  <span className="font-medium text-[var(--fg-primary)]">{acct.name}</span>
                  <span className="money-num text-[var(--fg-secondary)]">
                    {formatMoney(acct.current_balance, acct.currency, { compact: true })}
                  </span>
                </div>
              ))}
            </div>
          )}

          {walletGroups.quietOccasionalAccounts.length > 0 && (
            <div
              data-testid="occasional-wallets-foldout"
              className="overflow-hidden rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-surface)]"
            >
              <button
                type="button"
                onClick={() => setShowQuietOccasional((prev) => !prev)}
                aria-expanded={showQuietOccasional}
                data-testid="toggle-occasional-wallets-btn"
                className="flex min-h-[44px] w-full items-center justify-between gap-2 px-3.5 py-2.5 text-left transition-colors hover:bg-[var(--bg-elevated)]"
              >
                <div className="flex min-w-0 items-center gap-2">
                  <Plane className="h-3.5 w-3.5 shrink-0 text-[var(--fg-muted)]" />
                  <span className="truncate text-xs font-medium text-[var(--fg-secondary)]">
                    {pick(
                      `Ví phụ / Khi về VN (${walletGroups.quietOccasionalAccounts.length})`,
                      `Trip & Secondary Wallets (${walletGroups.quietOccasionalAccounts.length})`
                    )}
                    <span className="ml-1.5 text-[var(--fg-muted)]">
                      · {walletGroups.quietOccasionalAccounts.map((a) => a.name).join(", ")}
                    </span>
                  </span>
                </div>
                {showQuietOccasional ? (
                  <ChevronUp className="h-4 w-4 shrink-0 text-[var(--fg-muted)]" />
                ) : (
                  <ChevronDown className="h-4 w-4 shrink-0 text-[var(--fg-muted)]" />
                )}
              </button>

              {showQuietOccasional && (
                <div className="divide-y divide-[var(--border-hairline)] border-t border-[var(--border-hairline)]">
                  {walletGroups.quietOccasionalAccounts.map((acct) => (
                    <div
                      key={acct.id}
                      className="flex items-center justify-between gap-3 px-3.5 py-2.5 text-xs"
                    >
                      <div className="min-w-0">
                        <p className="truncate font-medium text-[var(--fg-primary)]">
                          {acct.name}
                        </p>
                        <p className="text-[11px] text-[var(--fg-muted)]">
                          {localizeAccountType(acct.account_type, lang)} ·{" "}
                          {pick("Không có giao dịch chu kỳ này", "Quiet this cycle")}
                        </p>
                      </div>
                      <div className="shrink-0 text-right">
                        <p className="money-num font-medium text-[var(--fg-primary)]">
                          {formatMoney(acct.current_balance, acct.currency)}
                        </p>
                        <p className="text-[10px] text-[var(--fg-muted)]">
                          {localizeUsageMode(acct.usage_mode, lang)}
                        </p>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {walletGroups.savingsAccounts.length > 0 && (
            <div className="flex flex-wrap gap-1.5">
              {walletGroups.savingsAccounts.map((acct) => (
                <span
                  key={acct.id}
                  className="inline-flex min-h-[34px] items-center gap-1.5 rounded-full border border-[var(--accent-safe)]/30 bg-[var(--accent-safe-soft)] px-2.5 text-[11px] font-medium text-[var(--accent-safe)]"
                >
                  <TrendingUp className="h-3 w-3 shrink-0" />
                  <span>{acct.name}</span>
                </span>
              ))}
            </div>
          )}
        </section>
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
