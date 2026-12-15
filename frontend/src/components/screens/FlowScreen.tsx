"use client";

import React, { useMemo, useState } from "react";
import {
  ArrowLeftRight,
  Briefcase,
  CircleHelp,
  HeartPulse,
  Home,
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
import { Badge } from "@/components/ui/badge";
import { SpendingDonutCard } from "@/components/flow/SpendingDonutCard";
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
  CategoryItem,
  ProactiveAlertItem,
  SafeToSpendResult,
  TransactionItem,
  UserProfile,
} from "@/lib/types";
import { cn } from "@/lib/utils";

const NON_EXPENSE_CATEGORY_SLUGS = new Set([
  "internal_transfer",
  "card_repayment",
  "ewallet_topup",
  "investment_savings",
  "p2p_settlement",
  "balance_adjustment",
]);

function isNonExpenseOrTransfer(tx: TransactionItem): boolean {
  if (tx.tx_type === "transfer" || tx.tx_type === "adjustment") return true;
  const slug = (tx.category_slug || "").toLowerCase();
  return NON_EXPENSE_CATEGORY_SLUGS.has(slug);
}

function isTrueExpense(tx: TransactionItem): boolean {
  return tx.tx_type === "expense" && !isNonExpenseOrTransfer(tx);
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
    case "ewallet_topup":
    case "investment_savings":
      return <ArrowLeftRight className={cls} />;
    case "balance_adjustment":
      return <Scale className={cls} />;
    default:
      return <CircleHelp className={cls} />;
  }
}

type FeedFilter = "EXPENSES" | "TRANSFERS_INVEST" | "JPY" | "VND";

interface FlowScreenProps {
  token: string;
  user: UserProfile;
  darkMode: boolean;
  safeToSpend: SafeToSpendResult | null;
  transactions: TransactionItem[];
  categories: CategoryItem[];
  alerts: ProactiveAlertItem[];
  baseCurrency: string;
  jpyToVndRate: number;
  breakdownRefreshKey: number;
  onSelectTransaction: (tx: TransactionItem) => void;
  onDismissAlert: (alertId: string) => void;
  onJumpToAnalyst: (question?: string) => void;
}

export function FlowScreen({
  token,
  user,
  darkMode,
  safeToSpend,
  transactions,
  categories,
  alerts,
  baseCurrency,
  jpyToVndRate,
  breakdownRefreshKey,
  onSelectTransaction,
  onDismissAlert,
  onJumpToAnalyst,
}: FlowScreenProps) {
  const { lang, pick } = useI18n();
  const [filter, setFilter] = useState<FeedFilter>("EXPENSES");

  const visibleTransactions = useMemo(
    () => transactions.filter((tx) => tx.status !== "merged_duplicate"),
    [transactions]
  );

  const filteredTx = useMemo(() => {
    return visibleTransactions.filter((tx) => {
      if (filter === "EXPENSES") return isTrueExpense(tx);
      if (filter === "TRANSFERS_INVEST") return isNonExpenseOrTransfer(tx);
      if (filter === "JPY") return tx.currency_original.toUpperCase() === "JPY";
      if (filter === "VND") return tx.currency_original.toUpperCase() === "VND";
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

  // Hero Safe-to-Spend calculations (strictly backend Decimal outputs)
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
  const isTight = safeToSpend !== null && safeTotal <= 0;

  const denom = isPaycheckCycle
    ? Math.max(monthlyIncome, fixedBills + savings + cycleVarSpent + Math.max(safeTotal, 0), 1)
    : Math.max(liquid, upcoming + savings + Math.max(safeTotal, 0), 1);
  const safePct = Math.max(0, Math.min(100, (Math.max(safeTotal, 0) / denom) * 100));

  // Max 1 thin proactive banner ONLY when a subscription renews in <= 3 days OR weekly digest
  const primaryAlert = useMemo(() => {
    for (const a of alerts) {
      if (a.alert_type === "ghost_subscription") {
        const days = a.payload_json?.days_until_due;
        if (typeof days === "number" && days <= 3) return a;
      }
      if (a.alert_type === "weekly_digest") return a;
    }
    return null;
  }, [alerts]);

  const formatAlertLine = (alert: ProactiveAlertItem): string => {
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
            `Sắp tự trừ (${days} ngày): ${prettyMerch} · ${amtStr}`,
            `Due in ${days}d: ${prettyMerch} · ${amtStr}`
          );
        }
        return pick(`Sắp tự trừ: ${prettyMerch} · ${amtStr}`, `Due soon: ${prettyMerch} · ${amtStr}`);
      }
    }
    return alert.title;
  };

  const filterLabels: Record<FeedFilter, string> = {
    EXPENSES: pick("Chi tiêu", "Expenses"),
    TRANSFERS_INVEST: pick("Chuyển & Đầu tư", "Transfers & Investing"),
    JPY: "JPY",
    VND: "VND",
  };

  return (
    <div className="space-y-5">
      {/* Optional Max-1-Line Thin Proactive Banner */}
      {primaryAlert && (
        <div
          data-testid="proactive-renewal-banner"
          className="flex items-center justify-between gap-2 rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3.5 py-1.5"
        >
          <button
            type="button"
            onClick={() =>
              onJumpToAnalyst(
                primaryAlert.alert_type === "ghost_subscription"
                  ? pick(
                      "Có gói đăng ký nào sắp tự trừ tiền không?",
                      "Do I have any recurring subscriptions coming up?"
                    )
                  : pick(
                      "Tóm tắt chi tiêu tuần này giúp mình",
                      "Summarize my spending this week"
                    )
              )
            }
            className="flex min-h-[44px] min-w-0 flex-1 items-center gap-2 text-left"
          >
            <span className="h-2 w-2 shrink-0 rounded-full bg-[var(--accent-warn)]" />
            <span className="truncate text-xs font-medium text-[var(--fg-primary)]">
              {formatAlertLine(primaryAlert)}
            </span>
          </button>
          <button
            type="button"
            aria-label={pick("Ẩn thông báo", "Dismiss alert")}
            onClick={() => onDismissAlert(primaryAlert.id)}
            className="flex min-h-[44px] min-w-[44px] shrink-0 items-center justify-center rounded-full text-[var(--fg-muted)] hover:bg-[var(--bg-subtle)] hover:text-[var(--fg-primary)]"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      )}

      {/* BLOCK 1: PURE HERO SAFE-TO-SPEND */}
      <section
        aria-label={pick("Hôm nay có thể tiêu", "Safe to Spend")}
        data-testid="flow-hero-sts"
        className="relative overflow-hidden rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-5"
      >
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-0 bg-dot-matrix opacity-[0.06] dark:opacity-[0.09]"
        />

        <div className="relative z-10 space-y-3.5">
          <div className="flex items-center justify-between gap-2">
            <div className="flex min-w-0 items-center gap-2">
              <span
                className={cn(
                  "h-2 w-2 shrink-0 rounded-full",
                  isTight ? "bg-[var(--accent-warn)]" : "bg-[var(--accent-safe)]"
                )}
              />
              <span className="micro-label truncate">
                {pick("HÔM NAY CÓ THỂ TIÊU", "SAFE TO SPEND TODAY")}
              </span>
            </div>
            <div className="flex shrink-0 items-center gap-1.5">
              {isTight && (
                <Badge variant="warn">{pick("Hơi sát", "Tight")}</Badge>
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

          <div className="space-y-1">
            <p
              data-testid="safe-to-spend-daily"
              className="money-num text-4xl font-semibold tracking-tight text-[var(--fg-primary)] sm:text-5xl"
            >
              {formatMoney(safeDaily, baseCurrency)}
            </p>
            <p className="text-xs text-[var(--fg-secondary)]">
              <span className="money-num font-medium text-[var(--fg-primary)]">
                {formatMoney(safeTotal, baseCurrency)}
              </span>{" "}
              {pick("còn lại chu kỳ này", "left this cycle")}
            </p>
          </div>

          {/* Single Thin Hairline Progress Bar */}
          <div className="h-1.5 w-full overflow-hidden rounded-full bg-[var(--bg-subtle)]">
            <div
              style={{ width: `${safePct}%` }}
              className={cn(
                "h-full rounded-full transition-all duration-300",
                isTight ? "bg-[var(--accent-warn)]" : "bg-[var(--accent-safe)]"
              )}
            />
          </div>
        </div>
      </section>

      {/* BLOCK 2: THIN-STROKE DONUT + CATEGORY ACCORDION */}
      <SpendingDonutCard
        token={token}
        baseCurrency={baseCurrency}
        userTimezone={user.timezone}
        jpyToVndRate={jpyToVndRate}
        darkMode={darkMode}
        refreshKey={breakdownRefreshKey}
        onSelectTransaction={onSelectTransaction}
      />

      {/* BLOCK 3: RECENT REAL EXPENSE TRANSACTIONS */}
      <section
        aria-label={pick("Giao dịch gần đây", "Recent transactions")}
        data-testid="flow-transactions-section"
        className="space-y-3"
      >
        <div className="space-y-2.5">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-xs font-mono font-semibold uppercase tracking-[0.12em] text-[var(--fg-primary)]">
              {pick(`GIAO DỊCH · ${filteredTx.length}`, `ACTIVITY · ${filteredTx.length}`)}
            </h2>
          </div>

          <div className="flex items-center gap-1.5 overflow-x-auto pb-0.5 no-scrollbar">
            {(["EXPENSES", "TRANSFERS_INVEST", "JPY", "VND"] as FeedFilter[]).map((f) => (
              <button
                key={f}
                type="button"
                onClick={() => setFilter(f)}
                data-testid={`flow-filter-${f.toLowerCase()}`}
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
        </div>

        <div className="overflow-hidden rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)]">
          {visibleTransactions.length === 0 ? (
            <div
              data-testid="flow-empty-feed-cta"
              className="px-5 py-8 text-center space-y-3"
            >
              <p className="text-sm font-semibold text-[var(--fg-primary)]">
                {pick("Chưa có giao dịch nào", "No transactions yet")}
              </p>
              <p className="text-xs leading-relaxed text-[var(--fg-secondary)]">
                {pick(
                  "Ghi khoản chi, chụp 1 hóa đơn hoặc gửi sao kê CSV/PDF ngay trong Trợ lí AI.",
                  "Log an expense, drop a receipt, or attach a CSV/PDF statement in AI Copilot."
                )}
              </p>
              <button
                type="button"
                onClick={() => onJumpToAnalyst()}
                className="inline-flex min-h-[44px] items-center gap-1.5 rounded-full border border-[var(--border-strong)] bg-[var(--bg-elevated)] px-4 text-xs font-semibold text-[var(--fg-primary)] transition-colors hover:border-[var(--fg-primary)]"
              >
                <Sparkles className="h-3.5 w-3.5 text-[var(--accent-safe)]" />
                {pick("Mở Trợ lí AI", "Open AI Copilot")}
              </button>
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
                    const isTransfer = tx.tx_type === "transfer";
                    const isIncome = tx.tx_type === "income" || tx.tx_type === "refund";
                    const isAdjustment = tx.tx_type === "adjustment";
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
                        data-testid="flow-tx-row"
                        className="flex min-h-[64px] w-full items-center justify-between gap-3 border-b border-[var(--border-hairline)] px-4 py-3 text-left transition-colors last:border-b-0 hover:bg-[var(--bg-elevated)] active:bg-[var(--bg-subtle)]"
                      >
                        <div className="flex min-w-0 items-center gap-3">
                          <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-elevated)]">
                            <CategoryIcon slug={tx.category_slug} />
                          </div>
                          <div className="min-w-0">
                            <p className="truncate text-[15px] font-medium leading-snug text-[var(--fg-primary)]">
                              {merchantLabel}
                            </p>
                            <p className="mt-0.5 truncate text-[11px] text-[var(--fg-muted)]">
                              {catLabel} · {formatChannelTag(tx.source_channel, lang)} ·{" "}
                              <span className="font-mono tabular-nums">
                                {formatTimeShort(tx.occurred_at, user.timezone)}
                              </span>
                            </p>
                          </div>
                        </div>

                        <div className="shrink-0 text-right">
                          <p
                            className={cn(
                              "money-num text-[15px] font-semibold",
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
                            <p className="money-num mt-0.5 text-[11px] text-[var(--fg-muted)]">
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
