"use client";

import React, { useMemo, useState } from "react";
import {
  AlertCircle,
  ArrowLeft,
  ArrowRight,
  Check,
  Loader2,
  LogOut,
  Mail,
  Moon,
  Pencil,
  Plus,
  Sparkles,
  Sun,
  Trash2,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { formatMoney, toNumeric } from "@/lib/format";
import { localizeUsageMode, useI18n } from "@/lib/i18n";
import type {
  CommitOnboardingAgentPayload,
  DeterministicPlanSummary,
  FixedObligationSlot,
  SavingsPresetKey,
  UserProfile,
} from "@/lib/types";
import { cn } from "@/lib/utils";

interface OnboardingSummaryViewProps {
  sessionId: string;
  user: UserProfile;
  plan: DeterministicPlanSummary;
  coachSummaryBrief?: string | null;
  canGoBack: boolean;
  committing: boolean;
  conflictEmail: string | null;
  switchingAccount: boolean;
  darkMode: boolean;
  onToggleTheme: () => void;
  onSignOut: () => void;
  onBack: () => void;
  onCommit: (payload: CommitOnboardingAgentPayload) => Promise<void>;
  onSwitchExistingEmail: (email: string) => Promise<void>;
}

function roundNiceJpy(amount: number): number {
  if (amount <= 0) return 0;
  const step = amount >= 5000 ? 1000 : 500;
  return Math.round(amount / step) * step;
}

export function OnboardingSummaryView({
  sessionId,
  user,
  plan,
  coachSummaryBrief,
  canGoBack,
  committing,
  conflictEmail,
  switchingAccount,
  darkMode,
  onToggleTheme,
  onSignOut,
  onBack,
  onCommit,
  onSwitchExistingEmail,
}: OnboardingSummaryViewProps) {
  const { lang, toggleLang, pick } = useI18n();
  const isGuest = Boolean(user.settings_json?.is_guest);

  const [incomeVal, setIncomeVal] = useState(
    String(Math.round(toNumeric(plan.monthly_income_base)))
  );
  const [paydayVal, setPaydayVal] = useState(String(plan.payday_day || 25));
  const [obligations, setObligations] = useState<FixedObligationSlot[]>(
    plan.fixed_obligations
  );
  const [presetKey, setPresetKey] = useState<SavingsPresetKey>(plan.selected_preset_key);
  const [customSavings, setCustomSavings] = useState(
    String(Math.round(toNumeric(plan.monthly_savings_goal_base)))
  );
  const [importStaged, setImportStaged] = useState(true);
  const [claimEmail, setClaimEmail] = useState("");
  const [editingIncome, setEditingIncome] = useState(false);
  const [addingBill, setAddingBill] = useState(false);
  const [newBillName, setNewBillName] = useState("");
  const [newBillAmount, setNewBillAmount] = useState("");

  // Live preview math mirrors backend Python Decimal engine (backend recomputes authoritatively on commit)
  const preview = useMemo(() => {
    const inc = Math.max(0, Math.round(toNumeric(incomeVal)));
    const fixed = obligations.reduce((acc, ob) => {
      const amt = Math.max(0, toNumeric(ob.amount));
      return acc + (ob.currency === "VND" ? Math.round(amt / 168) : Math.round(amt));
    }, 0);
    const disposable = Math.max(0, inc - fixed);

    const calcPresets: Array<{ key: SavingsPresetKey; pct: number; label: string; target: number }> = [
      {
        key: "relaxed",
        pct: 10,
        label: pick("Thoải mái", "Relaxed"),
        target: Math.min(disposable, roundNiceJpy(disposable * 0.1)),
      },
      {
        key: "balanced",
        pct: 20,
        label: pick("Cân bằng", "Balanced"),
        target: Math.min(disposable, roundNiceJpy(disposable * 0.2)),
      },
      {
        key: "ambitious",
        pct: 30,
        label: pick("Tiết kiệm mạnh", "Ambitious"),
        target: Math.min(disposable, roundNiceJpy(disposable * 0.3)),
      },
    ];

    let savings = 0;
    if (presetKey === "custom") {
      savings = Math.max(0, Math.round(toNumeric(customSavings)));
    } else {
      const hit = calcPresets.find((p) => p.key === presetKey);
      savings = hit ? hit.target : 0;
    }

    const safeMonthly = Math.max(0, disposable - savings);
    const safeDaily = Math.round(safeMonthly / 30);
    const safeWeekly = Math.round((safeMonthly * 7) / 30);
    return { inc, fixed, disposable, savings, safeMonthly, safeDaily, safeWeekly, calcPresets };
  }, [incomeVal, obligations, presetKey, customSavings, pick]);

  const handleSelectPreset = (key: SavingsPresetKey, target: number) => {
    setPresetKey(key);
    setCustomSavings(String(target));
  };

  const handleAddBill = () => {
    const name = newBillName.trim();
    const amt = Math.round(toNumeric(newBillAmount));
    if (!name || amt <= 0) return;
    setObligations((prev) => [
      ...prev,
      {
        id: `inline_${Date.now()}`,
        name,
        amount: String(amt),
        currency: "JPY",
        due_day: 25,
        category_slug: "housing_rent",
        source: "user",
      },
    ]);
    setNewBillName("");
    setNewBillAmount("");
    setAddingBill(false);
  };

  const handleConfirm = () => {
    const parsedPayday = Math.max(1, Math.min(28, Number.parseInt(paydayVal, 10) || 25));
    void onCommit({
      session_id: sessionId,
      monthly_income_jpy: String(preview.inc),
      payday_day: parsedPayday,
      monthly_savings_jpy: String(preview.savings),
      savings_preset_key: presetKey,
      fixed_obligations: obligations,
      accounts: plan.accounts,
      import_transactions: importStaged,
      claim_email: isGuest && claimEmail.trim() ? claimEmail.trim() : null,
    });
  };

  return (
    <div className="flex min-h-dvh flex-col bg-[var(--bg-canvas)] text-[var(--fg-primary)]">
      {/* TOP BAR */}
      <header className="sticky top-0 z-20 border-b border-[var(--border-hairline)] bg-[var(--bg-canvas)]/95 backdrop-blur-sm">
        <div className="mx-auto flex h-14 w-full max-w-xl items-center justify-between gap-2 px-4">
          {canGoBack ? (
            <button
              type="button"
              onClick={onBack}
              disabled={committing}
              data-testid="summary-back-btn"
              className="inline-flex min-h-[44px] items-center gap-1 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3 text-xs font-medium text-[var(--fg-secondary)] hover:border-[var(--border-strong)] hover:text-[var(--fg-primary)]"
            >
              <ArrowLeft className="h-3.5 w-3.5" />
              <span>{pick("Chỉnh lại", "Back")}</span>
            </button>
          ) : (
            <span className="font-mono text-xs font-semibold tracking-[0.18em]">ANFLOW</span>
          )}

          <span className="micro-label text-[var(--accent-safe)]">
            {pick("SẴN SÀNG XÁC NHẬN", "READY TO CONFIRM")}
          </span>

          <div className="flex items-center gap-1">
            <button
              type="button"
              onClick={toggleLang}
              data-testid="lang-toggle-btn"
              className="flex min-h-[44px] items-center gap-0.5 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-2.5 font-mono text-[10px] font-medium"
            >
              <span className={lang === "vi" ? "font-semibold text-[var(--fg-primary)]" : "text-[var(--fg-muted)]"}>
                VI
              </span>
              <span className="text-[var(--border-strong)]">/</span>
              <span className={lang === "en" ? "font-semibold text-[var(--fg-primary)]" : "text-[var(--fg-muted)]"}>
                EN
              </span>
            </button>
            <button
              type="button"
              onClick={onToggleTheme}
              aria-label={pick("Đổi giao diện Sáng / Tối", "Toggle theme")}
              className="flex min-h-[44px] min-w-[44px] items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-secondary)]"
            >
              {darkMode ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
            </button>
            <button
              type="button"
              onClick={onSignOut}
              aria-label={pick("Thoát", "Exit")}
              className="flex min-h-[44px] min-w-[44px] items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-secondary)]"
            >
              <LogOut className="h-4 w-4" />
            </button>
          </div>
        </div>
        <div className="h-[2px] w-full bg-[var(--accent-safe)]" />
      </header>

      <main className="mx-auto w-full max-w-xl flex-1 space-y-5 px-4 py-6 pb-10">
        {/* HERO SAFE-TO-SPEND CARD */}
        <section
          data-testid="onboarding-summary-hero"
          className="relative overflow-hidden rounded-[20px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-6"
        >
          <div
            aria-hidden="true"
            className="pointer-events-none absolute inset-0 bg-dot-matrix opacity-[0.06] dark:opacity-[0.09]"
          />
          <div className="relative z-10 space-y-4">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <span className="h-2 w-2 rounded-full bg-[var(--accent-safe)]" />
                <span className="micro-label">
                  {pick("HẠN MỨC AN TOÀN MỖI NGÀY", "DAILY SAFE-TO-SPEND")}
                </span>
              </div>
              <span className="money-num rounded-full border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-2.5 py-0.5 text-[11px] text-[var(--fg-secondary)]">
                {preview.inc > 0
                  ? `JPY · ${pick(`Ngày ${paydayVal}`, `Day ${paydayVal}`)}`
                  : pick("Theo dõi số dư", "Balance mode")}
              </span>
            </div>

            <div className="space-y-1">
              <p
                data-testid="summary-daily-safe-to-spend"
                className="money-num text-4xl font-semibold tracking-tight text-[var(--fg-primary)] sm:text-5xl"
              >
                {formatMoney(preview.safeDaily, "JPY")}
                <span className="ml-1 text-base font-normal text-[var(--fg-muted)]">
                  {pick("/ngày", "/day")}
                </span>
              </p>
              <p className="text-xs text-[var(--fg-secondary)]">
                <span className="money-num font-medium text-[var(--fg-primary)]">
                  {formatMoney(preview.safeWeekly, "JPY")}
                </span>
                {pick("/tuần · ", "/wk · ")}
                <span className="money-num font-medium text-[var(--fg-primary)]">
                  {formatMoney(preview.safeMonthly, "JPY")}
                </span>
                {pick(" cho sinh hoạt mỗi chu kỳ", " variable budget per cycle")}
              </p>
            </div>

            {/* 3-Column Cashflow Breakdown */}
            <div className="grid grid-cols-3 gap-2 border-t border-[var(--border-hairline)] pt-4">
              <div>
                <p className="text-[11px] text-[var(--fg-muted)]">{pick("Thu nhập", "Income")}</p>
                <p className="money-num mt-0.5 text-sm font-semibold text-[var(--fg-primary)]">
                  {formatMoney(preview.inc, "JPY")}
                </p>
              </div>
              <div>
                <p className="text-[11px] text-[var(--fg-muted)]">{pick("Cố định", "Fixed")}</p>
                <p className="money-num mt-0.5 text-sm font-medium text-[var(--fg-secondary)]">
                  −{formatMoney(preview.fixed, "JPY")}
                </p>
              </div>
              <div>
                <p className="text-[11px] text-[var(--fg-muted)]">{pick("Tiết kiệm", "Savings")}</p>
                <p className="money-num mt-0.5 text-sm font-medium text-[var(--accent-safe)]">
                  −{formatMoney(preview.savings, "JPY")}
                </p>
              </div>
            </div>
          </div>
        </section>

        {/* AI COACH SUMMARY BRIEF (GROUNDED 2-3 SENTENCES) */}
        {coachSummaryBrief && (
          <section
            data-testid="summary-coach-brief"
            className="flex items-start gap-2.5 rounded-[16px] border border-[var(--accent-safe)]/30 bg-[var(--accent-safe-soft)] px-4 py-3.5 text-xs leading-relaxed text-[var(--fg-primary)]"
          >
            <Sparkles className="mt-0.5 h-4 w-4 shrink-0 text-[var(--accent-safe)]" />
            <div className="space-y-1">
              <p className="micro-label text-[var(--accent-safe)]">
                {pick("NHẬN XÉT TỪ ANFLOW", "ANFLOW BRIEF")}
              </p>
              <p>{coachSummaryBrief}</p>
            </div>
          </section>
        )}

        {/* SAVINGS GOAL PRESETS (3 DETERMINISTIC LEVELS + INLINE CUSTOM) */}
        <section className="space-y-2.5 rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-4">
          <div className="flex items-center justify-between">
            <span className="micro-label">{pick("MỤC TIÊU TIẾT KIỆM", "SAVINGS TARGET")}</span>
            <span className="money-num text-xs font-semibold text-[var(--accent-safe)]">
              {formatMoney(preview.savings, "JPY")}/{pick("tháng", "mo")}
            </span>
          </div>
          <div className="grid grid-cols-3 gap-2">
            {preview.calcPresets.map((p) => {
              const active = presetKey === p.key;
              return (
                <button
                  key={p.key}
                  type="button"
                  onClick={() => handleSelectPreset(p.key, p.target)}
                  data-testid={`summary-preset-${p.key}`}
                  className={cn(
                    "flex min-h-[56px] flex-col items-start justify-center rounded-[12px] border px-3 py-2 text-left transition-colors",
                    active
                      ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                      : "border-[var(--border-hairline)] bg-[var(--bg-elevated)] hover:border-[var(--border-strong)]"
                  )}
                >
                  <span className="text-xs font-semibold">{p.label}</span>
                  <span className={cn("money-num text-[11px]", active ? "opacity-85" : "text-[var(--fg-muted)]")}>
                    {formatMoney(p.target, "JPY")} ({p.pct}%)
                  </span>
                </button>
              );
            })}
          </div>
          <div className="flex items-center gap-2 pt-1">
            <span className="text-xs text-[var(--fg-muted)]">
              {pick("Hoặc số cụ thể (JPY):", "Or exact (JPY):")}
            </span>
            <Input
              type="number"
              min={0}
              step={1000}
              value={customSavings}
              onChange={(e) => {
                setPresetKey("custom");
                setCustomSavings(e.target.value);
              }}
              data-testid="summary-custom-savings-input"
              className="money-num h-9 w-32 text-xs"
            />
          </div>
        </section>

        {/* INLINE EDIT: INCOME & PAYDAY + FIXED BILLS + ACCOUNTS */}
        <section className="divide-y divide-[var(--border-hairline)] overflow-hidden rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)]">
          {/* Income & Payday Row */}
          <div className="p-4 space-y-2.5">
            <div className="flex items-center justify-between gap-2">
              <div>
                <p className="text-xs font-semibold text-[var(--fg-primary)]">
                  {pick("Thu nhập nền & Ngày nhận lương", "Monthly Income & Payday")}
                </p>
                <p className="money-num text-xs text-[var(--fg-secondary)]">
                  {formatMoney(preview.inc, "JPY")} · {pick(`Ngày ${paydayVal}`, `Day ${paydayVal}`)}
                </p>
              </div>
              <button
                type="button"
                onClick={() => setEditingIncome((v) => !v)}
                className="inline-flex min-h-[36px] items-center gap-1 rounded-full border border-[var(--border-hairline)] px-3 text-xs font-medium text-[var(--fg-secondary)] hover:border-[var(--border-strong)]"
              >
                <Pencil className="h-3 w-3" />
                {editingIncome ? pick("Xong", "Done") : pick("Sửa", "Edit")}
              </button>
            </div>
            {editingIncome && (
              <div className="grid grid-cols-2 gap-2 pt-1">
                <div>
                  <label className="text-[11px] text-[var(--fg-muted)]">
                    {pick("Thu nhập (JPY)", "Income (JPY)")}
                  </label>
                  <Input
                    type="number"
                    min={0}
                    step={5000}
                    value={incomeVal}
                    onChange={(e) => setIncomeVal(e.target.value)}
                    data-testid="summary-income-input"
                    className="money-num mt-1 h-9 text-xs"
                  />
                </div>
                <div>
                  <label className="text-[11px] text-[var(--fg-muted)]">
                    {pick("Ngày lương (1-28)", "Payday (1-28)")}
                  </label>
                  <Input
                    type="number"
                    min={1}
                    max={28}
                    value={paydayVal}
                    onChange={(e) => setPaydayVal(e.target.value)}
                    data-testid="summary-payday-input"
                    className="money-num mt-1 h-9 text-xs"
                  />
                </div>
              </div>
            )}
          </div>

          {/* Fixed Obligations Row */}
          <div className="p-4 space-y-2.5">
            <div className="flex items-center justify-between gap-2">
              <p className="text-xs font-semibold text-[var(--fg-primary)]">
                {pick(`Khoản cố định (${obligations.length})`, `Fixed Bills (${obligations.length})`)}
              </p>
              <button
                type="button"
                onClick={() => setAddingBill((v) => !v)}
                className="inline-flex min-h-[36px] items-center gap-1 rounded-full border border-[var(--border-hairline)] px-3 text-xs font-medium text-[var(--fg-secondary)] hover:border-[var(--border-strong)]"
              >
                <Plus className="h-3 w-3" />
                {pick("Thêm", "Add")}
              </button>
            </div>

            {obligations.length > 0 ? (
              <div className="space-y-1.5">
                {obligations.map((ob) => (
                  <div
                    key={ob.id}
                    className="flex items-center justify-between gap-2 rounded-[10px] bg-[var(--bg-elevated)] px-3 py-2 text-xs"
                  >
                    <span className="truncate font-medium text-[var(--fg-primary)]">{ob.name}</span>
                    <div className="flex items-center gap-2">
                      <span className="money-num text-[var(--fg-secondary)]">
                        {formatMoney(ob.amount, ob.currency)}
                      </span>
                      <button
                        type="button"
                        onClick={() =>
                          setObligations((prev) => prev.filter((item) => item.id !== ob.id))
                        }
                        aria-label={pick("Xóa khoản cố định", "Remove fixed bill")}
                        className="text-[var(--fg-muted)] hover:text-[var(--fg-primary)]"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            ) : (
              <p className="text-xs text-[var(--fg-muted)]">
                {pick("Chưa có khoản cố định nào.", "No fixed bills added yet.")}
              </p>
            )}

            {addingBill && (
              <div className="flex items-center gap-2 pt-1">
                <Input
                  type="text"
                  value={newBillName}
                  onChange={(e) => setNewBillName(e.target.value)}
                  placeholder={pick("Tên khoản (VD: Tiền nhà)", "Bill name (e.g. Rent)")}
                  className="h-9 flex-1 text-xs"
                />
                <Input
                  type="number"
                  min={0}
                  value={newBillAmount}
                  onChange={(e) => setNewBillAmount(e.target.value)}
                  placeholder="¥"
                  className="money-num h-9 w-24 text-xs"
                />
                <Button type="button" size="sm" onClick={handleAddBill} className="h-9 px-3 text-xs">
                  {pick("Lưu", "Save")}
                </Button>
              </div>
            )}
          </div>

          {/* Accounts & Auto-Tagged Usage Modes */}
          <div className="p-4 space-y-2">
            <p className="text-xs font-semibold text-[var(--fg-primary)]">
              {pick("Tài khoản & Ví đã thiết lập", "Accounts & Wallets")}
            </p>
            <div className="flex flex-wrap gap-1.5">
              {plan.accounts.map((acct, idx) => (
                <span
                  key={`${acct.institution}-${idx}`}
                  className="inline-flex items-center gap-1.5 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-3 py-1 text-xs"
                >
                  <span className="font-medium text-[var(--fg-primary)]">
                    {acct.name || acct.institution}
                  </span>
                  <span className="text-[10px] text-[var(--fg-muted)]">
                    · {localizeUsageMode(acct.usage_mode, lang)}
                  </span>
                </span>
              ))}
            </div>
          </div>

          {/* Staged CSV/PDF Transactions Toggle */}
          {plan.staged_tx_count > 0 && (
            <div className="p-4 space-y-2">
              <label className="flex cursor-pointer items-start gap-2.5 text-xs">
                <input
                  type="checkbox"
                  checked={importStaged}
                  onChange={(e) => setImportStaged(e.target.checked)}
                  data-testid="summary-import-staged-checkbox"
                  className="mt-0.5 h-4 w-4 rounded accent-[var(--fg-primary)]"
                />
                <span className="leading-snug text-[var(--fg-primary)]">
                  {pick(
                    `Nhập sẵn ${plan.staged_tx_count} giao dịch từ sao kê vào sổ chi tiêu`,
                    `Import ${plan.staged_tx_count} statement transactions into your ledger`
                  )}
                </span>
              </label>
              {plan.day1_rules_preview.length > 0 && (
                <div className="flex flex-wrap gap-1.5 pl-6">
                  {plan.day1_rules_preview.map((r, i) => (
                    <span
                      key={i}
                      className="inline-flex items-center gap-1 rounded-full bg-[var(--accent-safe-soft)] px-2.5 py-0.5 text-[11px] text-[var(--accent-safe)]"
                    >
                      <Sparkles className="h-3 w-3" />
                      {r}
                    </span>
                  ))}
                </div>
              )}
            </div>
          )}
        </section>

        {/* OPTIONAL GUEST EMAIL CLAIM (ZERO LOGIN WALL) */}
        {isGuest && (
          <section className="space-y-2.5 rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-4">
            <div className="flex items-center gap-2">
              <Mail className="h-4 w-4 text-[var(--fg-secondary)]" />
              <p className="text-xs font-semibold text-[var(--fg-primary)]">
                {pick("Lưu dữ liệu bằng email (tuỳ chọn)", "Save with email (optional)")}
              </p>
            </div>
            <Input
              type="email"
              value={claimEmail}
              onChange={(e) => setClaimEmail(e.target.value)}
              data-testid="summary-claim-email-input"
              placeholder={pick("ban@example.com — bỏ trống để dùng ngay", "you@example.com — leave blank to continue as guest")}
              className="h-10 text-xs"
            />
            {conflictEmail && (
              <div className="space-y-2 rounded-[12px] border border-[var(--accent-warn)]/40 bg-[var(--accent-warn-soft)] p-3 text-xs text-[var(--accent-warn)]">
                <div className="flex items-start gap-2">
                  <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
                  <span>
                    {pick(
                      `Email ${conflictEmail} đã có tài khoản AnFlow. Bạn muốn đăng nhập và gộp dữ liệu vừa tạo không?`,
                      `An account already exists for ${conflictEmail}. Sign in and merge your staged data?`
                    )}
                  </span>
                </div>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={switchingAccount}
                  onClick={() => void onSwitchExistingEmail(conflictEmail)}
                  data-testid="summary-switch-existing-btn"
                  className="w-full text-xs font-semibold"
                >
                  {switchingAccount
                    ? pick("Đang chuyển tài khoản...", "Switching account...")
                    : pick("Đăng nhập & gộp dữ liệu", "Sign in & merge data")}
                </Button>
              </div>
            )}
          </section>
        )}

        {/* PRIMARY CTA */}
        <Button
          type="button"
          size="lg"
          disabled={committing}
          onClick={handleConfirm}
          data-testid="onboarding-commit-btn"
          className="h-12 w-full justify-between px-5 text-sm font-semibold"
        >
          <span className="inline-flex items-center gap-2">
            {committing ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <Check className="h-4 w-4" />
            )}
            <span>
              {committing
                ? pick("Đang hoàn tất thiết lập...", "Finalizing your AnFlow...")
                : pick("Bắt đầu dùng AnFlow", "Start using AnFlow")}
            </span>
          </span>
          <ArrowRight className="h-4 w-4" />
        </Button>
      </main>
    </div>
  );
}
