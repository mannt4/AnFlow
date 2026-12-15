"use client";

import React, { useEffect, useMemo, useState } from "react";
import {
  ArrowLeftRight,
  Briefcase,
  ChevronDown,
  ChevronUp,
  CircleHelp,
  HeartPulse,
  Home,
  Loader2,
  Repeat,
  Scale,
  ShoppingBag,
  ShoppingBasket,
  Store,
  Train,
  Users,
  Utensils,
  Zap,
} from "lucide-react";
import { getSpendingBreakdown, getTransactions } from "@/lib/api";
import {
  convertCurrencyDisplay,
  formatMoney,
  formatShortDate,
  toNumeric,
} from "@/lib/format";
import { localizeMerchantName, useI18n } from "@/lib/i18n";
import type {
  CategoryBreakdownItem,
  SpendingBreakdownResult,
  TransactionItem,
} from "@/lib/types";
import { cn } from "@/lib/utils";

type CyclePeriod = "current_cycle" | "previous_cycle";

// Restrained Nothing OS × Calm Tokyo Fintech palette (zero garish neon / scary red)
const DONUT_PALETTE_LIGHT = [
  "#181816", // Charcoal ink
  "#059669", // Calm Tokyo emerald
  "#57606A", // Architectural slate
  "#9A7B4F", // Warm Japanese cedar
  "#64748B", // Cool mist
  "#3F6258", // Deep moss
  "#8A8A84", // Stone grey
  "#B5B5AD", // Hairline pewter
];

const DONUT_PALETTE_DARK = [
  "#EDEDEA", // Bone ink
  "#10B981", // Calm Tokyo emerald
  "#94A3B8", // Slate mist
  "#C4A472", // Warm cedar
  "#6E7B8B", // Cool steel
  "#4D8071", // Deep moss
  "#73736D", // Stone grey
  "#474742", // Dark pewter
];

function CategoryGlyph({ slug }: { slug: string }) {
  const cls = "h-3.5 w-3.5 text-[var(--fg-secondary)]";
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

interface SpendingDonutCardProps {
  token: string;
  baseCurrency: string;
  userTimezone: string;
  jpyToVndRate: number;
  darkMode: boolean;
  refreshKey: number;
  onSelectTransaction: (tx: TransactionItem) => void;
}

export function SpendingDonutCard({
  token,
  baseCurrency,
  userTimezone,
  jpyToVndRate,
  darkMode,
  refreshKey,
  onSelectTransaction,
}: SpendingDonutCardProps) {
  const { lang, pick } = useI18n();
  const [period, setPeriod] = useState<CyclePeriod>("current_cycle");
  const [breakdown, setBreakdown] = useState<SpendingBreakdownResult | null>(null);
  const [cycleTxs, setCycleTxs] = useState<TransactionItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [expandedSlug, setExpandedSlug] = useState<string | null>(null);
  const [activeSlug, setActiveSlug] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      setLoading(true);
      try {
        const res = await getSpendingBreakdown(token, {
          period,
          exclude_non_expense: true,
          include_trip_accounts: false,
        });
        if (cancelled) return;
        setBreakdown(res);
        setExpandedSlug(null);
        setActiveSlug(null);

        // Fetch exact matching real expenses for this cycle so Accordion matches Donut 100%
        if (res.transaction_count > 0) {
          const txs = await getTransactions(token, {
            start_date: res.cycle_start_date,
            end_date: res.cycle_end_date,
            exclude_non_expense: true,
            include_trip_accounts: false,
            limit: 500,
          });
          if (!cancelled) {
            setCycleTxs(txs);
          }
        } else {
          setCycleTxs([]);
        }
      } catch {
        if (!cancelled) {
          setBreakdown(null);
          setCycleTxs([]);
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    };
    void load();
    return () => {
      cancelled = true;
    };
  }, [token, period, baseCurrency, refreshKey]);

  const categories: CategoryBreakdownItem[] = useMemo(
    () => breakdown?.categories ?? [],
    [breakdown]
  );

  const txsByCategory = useMemo(() => {
    const map = new Map<string, TransactionItem[]>();
    for (const tx of cycleTxs) {
      const slug = tx.category_slug || "other_expense";
      const list = map.get(slug) ?? [];
      list.push(tx);
      map.set(slug, list);
    }
    return map;
  }, [cycleTxs]);

  const palette = darkMode ? DONUT_PALETTE_DARK : DONUT_PALETTE_LIGHT;

  // Compute SVG thin-stroke donut arcs
  const radius = 72;
  const circumference = 2 * Math.PI * radius;
  const gapPx = categories.length > 1 ? 2.5 : 0;

  const slices = useMemo(() => {
    let cumulativeFraction = 0;
    return categories.map((cat, idx) => {
      const pct = Math.max(0, toNumeric(cat.share_pct));
      const fraction = pct / 100;
      const rawLen = fraction * circumference;
      const visibleLen = Math.max(0, rawLen - gapPx);
      const offset = -cumulativeFraction * circumference;
      cumulativeFraction += fraction;
      return {
        cat,
        color: palette[idx % palette.length],
        dashArray: `${visibleLen} ${Math.max(0, circumference - visibleLen)}`,
        dashOffset: offset,
      };
    });
  }, [categories, circumference, gapPx, palette]);

  const focusedCategory = useMemo(() => {
    const targetSlug = activeSlug || expandedSlug;
    if (!targetSlug) return null;
    return categories.find((c) => c.category_slug === targetSlug) ?? null;
  }, [activeSlug, expandedSlug, categories]);

  const formatCycleSpan = () => {
    if (!breakdown) return "";
    const s = breakdown.cycle_start_date.slice(5).replace("-", "/");
    const e = breakdown.cycle_end_date.slice(5).replace("-", "/");
    return `${s} – ${e}`;
  };

  const effBaseCcy = (breakdown?.base_currency || baseCurrency).toUpperCase();
  const totalSpent = toNumeric(breakdown?.total_spent_base);

  return (
    <section
      aria-label={pick("Chi tiêu theo danh mục", "Spending by category")}
      data-testid="spending-donut-card"
      className="overflow-hidden rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)]"
    >
      {/* Header + Current / Previous Cycle Segmented Toggle */}
      <div className="flex flex-wrap items-center justify-between gap-2 px-4 pt-4 pb-3">
        <div className="min-w-0">
          <h2 className="text-xs font-mono font-semibold uppercase tracking-[0.12em] text-[var(--fg-primary)]">
            {pick("CHI TIÊU THEO DANH MỤC", "SPENDING BY CATEGORY")}
          </h2>
          {breakdown && (
            <p className="mt-0.5 font-mono text-[11px] tabular-nums text-[var(--fg-muted)]">
              {formatCycleSpan()}
            </p>
          )}
        </div>

        <div
          role="tablist"
          aria-label={pick("Chọn chu kỳ", "Select cycle")}
          className="inline-flex rounded-full border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-0.5"
        >
          {(
            [
              { key: "current_cycle", label: pick("Kỳ này", "This cycle") },
              { key: "previous_cycle", label: pick("Kỳ trước", "Prev cycle") },
            ] as const
          ).map((tab) => {
            const active = period === tab.key;
            return (
              <button
                key={tab.key}
                type="button"
                role="tab"
                aria-selected={active}
                data-testid={`donut-period-${tab.key}`}
                onClick={() => setPeriod(tab.key)}
                className={cn(
                  "min-h-[44px] rounded-full px-3 text-xs font-medium transition-colors",
                  active
                    ? "bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                    : "text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
                )}
              >
                {tab.label}
              </button>
            );
          })}
        </div>
      </div>

      {/* SVG Thin-Stroke Donut */}
      {loading ? (
        <div className="flex h-52 items-center justify-center gap-2 text-xs text-[var(--fg-muted)]">
          <Loader2 className="h-4 w-4 animate-spin" />
          <span>{pick("Đang tính chi tiêu...", "Calculating spending...")}</span>
        </div>
      ) : categories.length === 0 ? (
        <div
          data-testid="donut-empty-state"
          className="flex flex-col items-center justify-center px-5 py-8 text-center"
        >
          <div className="relative flex h-36 w-36 items-center justify-center">
            <svg viewBox="0 0 180 180" className="h-full w-full -rotate-90">
              <circle
                cx="90"
                cy="90"
                r={radius}
                fill="none"
                stroke="var(--border-hairline)"
                strokeWidth="8"
              />
            </svg>
            <div className="absolute inset-0 flex flex-col items-center justify-center">
              <span className="money-num text-xl font-semibold text-[var(--fg-primary)]">
                {formatMoney(0, effBaseCcy)}
              </span>
              <span className="mt-0.5 text-[10px] font-mono uppercase tracking-[0.1em] text-[var(--fg-muted)]">
                0 TX
              </span>
            </div>
          </div>
          <p className="mt-3 text-xs text-[var(--fg-muted)]">
            {pick(
              "Chưa có chi tiêu thật trong kỳ này",
              "No real expenses recorded in this cycle yet"
            )}
          </p>
        </div>
      ) : (
        <>
          <div className="flex flex-col items-center px-4 pb-4">
            <div className="relative flex h-48 w-48 items-center justify-center">
              <svg
                viewBox="0 0 180 180"
                className="h-full w-full -rotate-90"
                role="img"
                aria-label={pick("Biểu đồ tròn phân bổ chi tiêu", "Spending donut chart")}
              >
                {/* Hairline subtle track */}
                <circle
                  cx="90"
                  cy="90"
                  r={radius}
                  fill="none"
                  stroke="var(--bg-subtle)"
                  strokeWidth="9"
                />

                {slices.map(({ cat, color, dashArray, dashOffset }) => {
                  const isHighlighted =
                    focusedCategory?.category_slug === cat.category_slug;
                  const isDimmed = Boolean(focusedCategory) && !isHighlighted;
                  return (
                    <circle
                      key={cat.category_slug}
                      cx="90"
                      cy="90"
                      r={radius}
                      fill="none"
                      stroke={color}
                      strokeWidth={isHighlighted ? 12 : 9}
                      strokeDasharray={dashArray}
                      strokeDashoffset={dashOffset}
                      strokeLinecap="butt"
                      onMouseEnter={() => setActiveSlug(cat.category_slug)}
                      onMouseLeave={() => setActiveSlug(null)}
                      onClick={() =>
                        setExpandedSlug((prev) =>
                          prev === cat.category_slug ? null : cat.category_slug
                        )
                      }
                      className={cn(
                        "cursor-pointer transition-all duration-200",
                        isDimmed ? "opacity-35" : "opacity-100"
                      )}
                    />
                  );
                })}
              </svg>

              {/* Center Total / Focused Slice Readout */}
              <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center px-5 text-center">
                <span className="max-w-[116px] truncate font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--fg-muted)]">
                  {focusedCategory
                    ? lang === "vi"
                      ? focusedCategory.name_vi
                      : focusedCategory.name_en
                    : pick("TỔNG CHI THẬT", "REAL SPENT")}
                </span>
                <span
                  data-testid="donut-center-total"
                  className="money-num mt-1 text-xl font-semibold tracking-tight text-[var(--fg-primary)]"
                >
                  {formatMoney(
                    focusedCategory ? focusedCategory.total_base : totalSpent,
                    effBaseCcy,
                    { compact: effBaseCcy === "VND" }
                  )}
                </span>
                <span className="money-num mt-0.5 text-[11px] text-[var(--fg-muted)]">
                  {focusedCategory
                    ? `${Math.round(toNumeric(focusedCategory.share_pct))}% · ${focusedCategory.tx_count} tx`
                    : pick(
                        `${breakdown?.transaction_count ?? 0} giao dịch`,
                        `${breakdown?.transaction_count ?? 0} tx`
                      )}
                </span>
              </div>
            </div>
          </div>

          {/* Flat Hairline Category Accordion */}
          <div className="divide-y divide-[var(--border-hairline)] border-t border-[var(--border-hairline)]">
            {slices.map(({ cat, color }) => {
              const isOpen = expandedSlug === cat.category_slug;
              const catLabel = lang === "vi" ? cat.name_vi : cat.name_en;
              const catTxs = txsByCategory.get(cat.category_slug) ?? [];
              const pctRounded = toNumeric(cat.share_pct).toFixed(0);

              return (
                <div key={cat.category_slug}>
                  <button
                    type="button"
                    aria-expanded={isOpen}
                    data-testid={`donut-accordion-${cat.category_slug}`}
                    onMouseEnter={() => setActiveSlug(cat.category_slug)}
                    onMouseLeave={() => setActiveSlug(null)}
                    onClick={() =>
                      setExpandedSlug((prev) =>
                        prev === cat.category_slug ? null : cat.category_slug
                      )
                    }
                    className={cn(
                      "flex min-h-[52px] w-full items-center justify-between gap-3 px-4 py-2.5 text-left transition-colors hover:bg-[var(--bg-elevated)]",
                      isOpen && "bg-[var(--bg-elevated)]"
                    )}
                  >
                    <div className="flex min-w-0 items-center gap-2.5">
                      <span
                        className="h-2.5 w-2.5 shrink-0 rounded-full"
                        style={{ backgroundColor: color }}
                      />
                      <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)]">
                        <CategoryGlyph slug={cat.category_slug} />
                      </span>
                      <div className="min-w-0">
                        <p className="truncate text-sm font-medium text-[var(--fg-primary)]">
                          {catLabel}
                        </p>
                        <p className="text-[11px] text-[var(--fg-muted)]">
                          {pick(`${cat.tx_count} giao dịch`, `${cat.tx_count} tx`)}
                        </p>
                      </div>
                    </div>

                    <div className="flex shrink-0 items-center gap-2.5">
                      <div className="text-right">
                        <p className="money-num text-sm font-semibold text-[var(--fg-primary)]">
                          {formatMoney(cat.total_base, effBaseCcy)}
                        </p>
                        <p className="money-num text-[11px] text-[var(--fg-muted)]">
                          {pctRounded}%
                        </p>
                      </div>
                      {isOpen ? (
                        <ChevronUp className="h-4 w-4 text-[var(--fg-muted)]" />
                      ) : (
                        <ChevronDown className="h-4 w-4 text-[var(--fg-muted)]" />
                      )}
                    </div>
                  </button>

                  {isOpen && (
                    <div
                      data-testid={`donut-accordion-panel-${cat.category_slug}`}
                      className="divide-y divide-[var(--border-hairline)] border-t border-[var(--border-hairline)] bg-[var(--bg-elevated)]/60"
                    >
                      {catTxs.length === 0 ? (
                        <p className="px-4 py-3 text-xs text-[var(--fg-muted)]">
                          {pick("Không có chi tiết giao dịch.", "No transaction items.")}
                        </p>
                      ) : (
                        catTxs.map((tx) => {
                          const showConv =
                            tx.currency_original.toUpperCase() !== effBaseCcy;
                          const convVal = showConv
                            ? convertCurrencyDisplay(
                                tx.amount_original,
                                tx.currency_original,
                                effBaseCcy,
                                jpyToVndRate
                              )
                            : 0;
                          return (
                            <button
                              key={tx.id}
                              type="button"
                              onClick={() => onSelectTransaction(tx)}
                              className="flex min-h-[48px] w-full items-center justify-between gap-3 px-4 py-2.5 pl-12 text-left transition-colors hover:bg-[var(--bg-subtle)]/70"
                            >
                              <div className="min-w-0">
                                <p className="truncate text-xs font-medium text-[var(--fg-primary)]">
                                  {localizeMerchantName(
                                    tx.merchant_normalized || tx.merchant_raw_sanitized,
                                    tx.tx_type,
                                    lang
                                  )}
                                </p>
                                <p className="mt-0.5 font-mono text-[10px] tabular-nums text-[var(--fg-muted)]">
                                  {formatShortDate(tx.occurred_at, userTimezone, lang)}
                                </p>
                              </div>
                              <div className="shrink-0 text-right">
                                <p className="money-num text-xs font-semibold text-[var(--fg-primary)]">
                                  {formatMoney(tx.amount_original, tx.currency_original)}
                                </p>
                                {showConv && (
                                  <p className="money-num text-[10px] text-[var(--fg-muted)]">
                                    ≈ {formatMoney(convVal, effBaseCcy)}
                                  </p>
                                )}
                              </div>
                            </button>
                          );
                        })
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </>
      )}
    </section>
  );
}
