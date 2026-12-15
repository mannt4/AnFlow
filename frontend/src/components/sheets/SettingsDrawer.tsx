"use client";

import React, { useEffect, useState } from "react";
import {
  Check,
  Loader2,
  LogOut,
  Mail,
  Moon,
  Plus,
  Scale,
  SlidersHorizontal,
  Sun,
  Trash2,
  Wallet,
} from "lucide-react";
import {
  Drawer,
  DrawerContent,
  DrawerDescription,
  DrawerHeader,
  DrawerTitle,
} from "@/components/ui/drawer";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Badge } from "@/components/ui/badge";
import { AutoForwardSetup } from "@/components/analyst/AutoForwardSetup";
import {
  claimGuestEmail,
  createObligation,
  deleteObligation,
  updateMe,
} from "@/lib/api";
import { formatMoney, toNumeric } from "@/lib/format";
import {
  localizeAccountType,
  localizeCadence,
  localizeUsageMode,
  useI18n,
} from "@/lib/i18n";
import type {
  AccountItem,
  AuthTokenResponse,
  ObligationItem,
  UserProfile,
} from "@/lib/types";
import { cn } from "@/lib/utils";

interface SettingsDrawerProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  token: string;
  user: UserProfile;
  isSandbox: boolean;
  accounts: AccountItem[];
  obligations: ObligationItem[];
  baseCurrency: string;
  jpyToVndRate: number;
  darkMode: boolean;
  switchingCcy: boolean;
  onToggleTheme: () => void;
  onSwitchBaseCurrency: () => Promise<void> | void;
  onOpenReconcile: () => void;
  onUserUpdated: (user: UserProfile) => void;
  onEmailClaimed: (auth: AuthTokenResponse) => void;
  onWorkspaceMutated: () => Promise<void> | void;
  onSignOut: () => void;
  onToast: (text: string, tone?: "safe" | "neutral" | "warn") => void;
}

function nextMonthlyDueDateIso(dueDay: number): string {
  const clamped = Math.max(1, Math.min(28, Math.round(dueDay)));
  const now = new Date();
  const y = now.getFullYear();
  const m = now.getMonth() + 1;
  return `${y}-${String(m).padStart(2, "0")}-${String(clamped).padStart(2, "0")}`;
}

export function SettingsDrawer({
  open,
  onOpenChange,
  token,
  user,
  isSandbox,
  accounts,
  obligations,
  baseCurrency,
  jpyToVndRate,
  darkMode,
  switchingCcy,
  onToggleTheme,
  onSwitchBaseCurrency,
  onOpenReconcile,
  onUserUpdated,
  onEmailClaimed,
  onWorkspaceMutated,
  onSignOut,
  onToast,
}: SettingsDrawerProps) {
  const { lang, setLang, pick } = useI18n();

  // Section 1: Budget & Fixed Bills
  const [incomeDraft, setIncomeDraft] = useState("");
  const [paydayDraft, setPaydayDraft] = useState("25");
  const [savingsDraft, setSavingsDraft] = useState("");
  const [savingBudget, setSavingBudget] = useState(false);

  const [showAddOb, setShowAddOb] = useState(false);
  const [obName, setObName] = useState("");
  const [obAmount, setObAmount] = useState("");
  const [obDueDay, setObDueDay] = useState("25");
  const [savingOb, setSavingOb] = useState(false);
  const [deletingObId, setDeletingObId] = useState<string | null>(null);

  // Section 4: Guest Claim Email
  const [claimEmailInput, setClaimEmailInput] = useState("");
  const [claimingEmail, setClaimingEmail] = useState(false);

  useEffect(() => {
    if (!open) return;
    const s = user.settings_json ?? {};
    const inc = toNumeric(String(s.monthly_income ?? "0"));
    const sav = toNumeric(String(s.monthly_savings_target ?? "0"));
    const pday = Number(s.cycle_start_day ?? 1) || 1;
    setIncomeDraft(inc > 0 ? String(Math.round(inc)) : "");
    setSavingsDraft(sav > 0 ? String(Math.round(sav)) : "");
    setPaydayDraft(String(Math.max(1, Math.min(28, pday))));
  }, [open, user.settings_json]);

  const handleSaveBudget = async (e: React.FormEvent) => {
    e.preventDefault();
    setSavingBudget(true);
    try {
      const cleanInc = incomeDraft.replace(/,/g, "").trim();
      const cleanSav = savingsDraft.replace(/,/g, "").trim();
      const pdayNum = Math.max(1, Math.min(28, Number.parseInt(paydayDraft, 10) || 1));
      const incVal = cleanInc && !Number.isNaN(Number(cleanInc)) ? cleanInc : "0";
      const savVal = cleanSav && !Number.isNaN(Number(cleanSav)) ? cleanSav : "0";

      const updated = await updateMe(token, {
        monthly_income: incVal,
        monthly_savings_target: savVal,
        cycle_start_day: pdayNum,
        budget_mode: Number(incVal) > 0 ? "paycheck_cycle" : undefined,
      });
      onUserUpdated(updated);
      await onWorkspaceMutated();
      onToast(
        pick("Đã lưu kế hoạch ngân sách", "Budget settings saved"),
        "safe"
      );
    } catch (err) {
      onToast(
        err instanceof Error
          ? err.message
          : pick("Không thể lưu ngân sách", "Could not save budget"),
        "warn"
      );
    } finally {
      setSavingBudget(false);
    }
  };

  const handleAddObligation = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleanName = obName.trim();
    const cleanAmt = obAmount.replace(/,/g, "").trim();
    if (!cleanName || !cleanAmt || Number.isNaN(Number(cleanAmt)) || Number(cleanAmt) <= 0) {
      return;
    }
    setSavingOb(true);
    try {
      const due = Math.max(1, Math.min(28, Number.parseInt(obDueDay, 10) || 25));
      await createObligation(token, {
        name: cleanName,
        merchant_pattern: cleanName.toUpperCase(),
        amount: cleanAmt,
        currency: baseCurrency,
        cadence: "monthly",
        next_due_date: nextMonthlyDueDateIso(due),
        is_confirmed: true,
      });
      setObName("");
      setObAmount("");
      setShowAddOb(false);
      await onWorkspaceMutated();
      onToast(
        pick(`Đã thêm khoản cố định · ${cleanName}`, `Added fixed bill · ${cleanName}`),
        "safe"
      );
    } catch (err) {
      onToast(
        err instanceof Error
          ? err.message
          : pick("Không thể thêm chi cố định", "Could not add fixed bill"),
        "warn"
      );
    } finally {
      setSavingOb(false);
    }
  };

  const handleDeleteObligation = async (ob: ObligationItem) => {
    setDeletingObId(ob.id);
    try {
      await deleteObligation(token, ob.id);
      await onWorkspaceMutated();
      onToast(
        pick(`Đã xóa · ${ob.name}`, `Removed · ${ob.name}`),
        "neutral"
      );
    } catch (err) {
      onToast(
        err instanceof Error
          ? err.message
          : pick("Không thể xóa khoản cố định", "Could not delete fixed bill"),
        "warn"
      );
    } finally {
      setDeletingObId(null);
    }
  };

  const handleClaimEmail = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleaned = claimEmailInput.trim();
    if (!cleaned) return;
    setClaimingEmail(true);
    try {
      const res = await claimGuestEmail(token, cleaned);
      onEmailClaimed(res);
      setClaimEmailInput("");
      onToast(
        pick("Đã gắn email lưu giữ tài khoản", "Account email saved"),
        "safe"
      );
    } catch (err) {
      onToast(
        err instanceof Error
          ? err.message
          : pick("Không thể lưu email lúc này", "Could not link email"),
        "warn"
      );
    } finally {
      setClaimingEmail(false);
    }
  };

  const isGuest = !isSandbox && user.settings_json?.is_guest === true;

  return (
    <Drawer open={open} onOpenChange={onOpenChange}>
      <DrawerContent data-testid="settings-drawer">
        <DrawerHeader className="pb-3">
          <span className="micro-label">{pick("CÀI ĐẶT", "SETTINGS")}</span>
          <DrawerTitle>{pick("Tùy chỉnh AnFlow", "AnFlow Preferences")}</DrawerTitle>
          <DrawerDescription>
            {user.display_name} · {user.email}
          </DrawerDescription>
        </DrawerHeader>

        <div className="space-y-6 pb-4">
          {/* 1. NGÂN SÁCH & CHI CỐ ĐỊNH */}
          <section
            data-testid="settings-section-budget"
            className="space-y-3 rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-4"
          >
            <div className="flex items-center gap-2">
              <SlidersHorizontal className="h-4 w-4 text-[var(--fg-secondary)]" />
              <h3 className="text-xs font-mono font-semibold uppercase tracking-[0.12em] text-[var(--fg-primary)]">
                {pick("Ngân sách & Chi cố định", "Budget & Fixed Bills")}
              </h3>
            </div>

            <form onSubmit={handleSaveBudget} className="space-y-3">
              <div className="grid grid-cols-2 gap-2.5">
                <div className="space-y-1">
                  <label
                    htmlFor="settings-income-input"
                    className="block text-[11px] font-medium text-[var(--fg-secondary)]"
                  >
                    {pick(`Lương nền (${baseCurrency})`, `Base income (${baseCurrency})`)}
                  </label>
                  <Input
                    id="settings-income-input"
                    inputMode="numeric"
                    value={incomeDraft}
                    onChange={(e) => setIncomeDraft(e.target.value.replace(/[^\d.,]/g, ""))}
                    placeholder={baseCurrency === "VND" ? "25000000" : "280000"}
                    className="font-mono text-sm tabular-nums"
                  />
                </div>
                <div className="space-y-1">
                  <label
                    htmlFor="settings-payday-input"
                    className="block text-[11px] font-medium text-[var(--fg-secondary)]"
                  >
                    {pick("Ngày lương (1–28)", "Payday (1–28)")}
                  </label>
                  <Input
                    id="settings-payday-input"
                    inputMode="numeric"
                    value={paydayDraft}
                    onChange={(e) => setPaydayDraft(e.target.value.replace(/[^\d]/g, ""))}
                    placeholder="25"
                    className="font-mono text-sm tabular-nums"
                  />
                </div>
              </div>

              <div className="flex items-end gap-2">
                <div className="flex-1 space-y-1">
                  <label
                    htmlFor="settings-savings-input"
                    className="block text-[11px] font-medium text-[var(--fg-secondary)]"
                  >
                    {pick(
                      `Mục tiêu tiết kiệm / tháng (${baseCurrency})`,
                      `Monthly savings goal (${baseCurrency})`
                    )}
                  </label>
                  <Input
                    id="settings-savings-input"
                    inputMode="numeric"
                    value={savingsDraft}
                    onChange={(e) => setSavingsDraft(e.target.value.replace(/[^\d.,]/g, ""))}
                    placeholder={baseCurrency === "VND" ? "5000000" : "50000"}
                    className="font-mono text-sm tabular-nums"
                  />
                </div>
                <Button
                  type="submit"
                  size="sm"
                  disabled={savingBudget}
                  data-testid="settings-save-budget-btn"
                  className="min-h-[44px] shrink-0 px-4 text-xs font-semibold"
                >
                  {savingBudget ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Check className="h-3.5 w-3.5" />
                  )}
                  {pick("Lưu", "Save")}
                </Button>
              </div>
            </form>

            {/* Fixed Obligations List */}
            <div className="border-t border-[var(--border-hairline)] pt-3 space-y-2">
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs font-medium text-[var(--fg-secondary)]">
                  {pick(
                    `Chi cố định hàng tháng (${obligations.length})`,
                    `Recurring bills (${obligations.length})`
                  )}
                </span>
                <button
                  type="button"
                  onClick={() => setShowAddOb((p) => !p)}
                  data-testid="settings-add-obligation-toggle"
                  className="inline-flex min-h-[44px] items-center gap-1 text-xs font-semibold text-[var(--accent-safe)] hover:underline"
                >
                  <Plus className="h-3.5 w-3.5" />
                  {pick("Thêm", "Add")}
                </button>
              </div>

              {showAddOb && (
                <form
                  onSubmit={handleAddObligation}
                  className="space-y-2 rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-3"
                >
                  <Input
                    value={obName}
                    onChange={(e) => setObName(e.target.value)}
                    placeholder={pick("Tên khoản (VD: Tiền nhà, Wi-Fi)", "Bill name (e.g. Rent, Wi-Fi)")}
                    required
                  />
                  <div className="grid grid-cols-2 gap-2">
                    <Input
                      inputMode="numeric"
                      value={obAmount}
                      onChange={(e) => setObAmount(e.target.value.replace(/[^\d.,]/g, ""))}
                      placeholder={pick(`Số tiền (${baseCurrency})`, `Amount (${baseCurrency})`)}
                      className="font-mono tabular-nums"
                      required
                    />
                    <Input
                      inputMode="numeric"
                      value={obDueDay}
                      onChange={(e) => setObDueDay(e.target.value.replace(/[^\d]/g, ""))}
                      placeholder={pick("Ngày (1–28)", "Due day (1–28)")}
                      className="font-mono tabular-nums"
                    />
                  </div>
                  <div className="flex justify-end gap-2">
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={() => setShowAddOb(false)}
                    >
                      {pick("Hủy", "Cancel")}
                    </Button>
                    <Button type="submit" size="sm" disabled={savingOb}>
                      {savingOb ? "..." : pick("Lưu khoản cố định", "Save bill")}
                    </Button>
                  </div>
                </form>
              )}

              {obligations.length > 0 && (
                <div className="divide-y divide-[var(--border-hairline)] rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-surface)]">
                  {obligations.map((ob) => (
                    <div
                      key={ob.id}
                      className="flex items-center justify-between gap-2 px-3 py-2"
                    >
                      <div className="min-w-0">
                        <p className="truncate text-xs font-medium text-[var(--fg-primary)]">
                          {ob.name}
                        </p>
                        <p className="text-[11px] text-[var(--fg-muted)]">
                          {localizeCadence(ob.cadence, lang)} · {ob.next_due_date}
                        </p>
                      </div>
                      <div className="flex shrink-0 items-center gap-1.5">
                        <span className="money-num text-xs font-semibold text-[var(--fg-primary)]">
                          {formatMoney(ob.amount, ob.currency)}
                        </span>
                        <button
                          type="button"
                          disabled={deletingObId === ob.id}
                          onClick={() => void handleDeleteObligation(ob)}
                          aria-label={pick(`Xóa ${ob.name}`, `Delete ${ob.name}`)}
                          className="flex min-h-[44px] min-w-[44px] items-center justify-center rounded-full text-[var(--fg-muted)] hover:bg-[var(--bg-subtle)] hover:text-[var(--fg-primary)]"
                        >
                          {deletingObId === ob.id ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin" />
                          ) : (
                            <Trash2 className="h-3.5 w-3.5" />
                          )}
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </section>

          {/* 2. VÍ & ĐỐI SOÁT SỐ DƯ */}
          <section
            data-testid="settings-section-wallets"
            className="space-y-3 rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-4"
          >
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Wallet className="h-4 w-4 text-[var(--fg-secondary)]" />
                <h3 className="text-xs font-mono font-semibold uppercase tracking-[0.12em] text-[var(--fg-primary)]">
                  {pick("Ví & Đối soát số dư", "Wallets & Balance")}
                </h3>
              </div>
              <span className="money-num text-[11px] text-[var(--fg-muted)]">
                1 JPY = {jpyToVndRate.toFixed(1)} VND
              </span>
            </div>

            {accounts.length > 0 ? (
              <div className="divide-y divide-[var(--border-hairline)] rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-surface)]">
                {accounts.map((acct) => (
                  <div
                    key={acct.id}
                    className="flex items-center justify-between gap-2.5 px-3 py-2.5"
                  >
                    <div className="min-w-0">
                      <div className="flex items-center gap-1.5">
                        <p className="truncate text-xs font-semibold text-[var(--fg-primary)]">
                          {acct.name}
                        </p>
                        <Badge variant="outline" className="text-[10px]">
                          {localizeUsageMode(acct.usage_mode, lang)}
                        </Badge>
                      </div>
                      <p className="mt-0.5 text-[11px] text-[var(--fg-muted)]">
                        {localizeAccountType(acct.account_type, lang)} · {acct.currency}
                      </p>
                    </div>
                    <span className="money-num shrink-0 text-xs font-semibold text-[var(--fg-primary)]">
                      {formatMoney(acct.current_balance, acct.currency)}
                    </span>
                  </div>
                ))}
              </div>
            ) : (
              <p className="text-xs text-[var(--fg-muted)]">
                {pick("Chưa có tài khoản hoặc ví nào.", "No wallets added yet.")}
              </p>
            )}

            <Button
              type="button"
              variant="outline"
              data-testid="settings-open-reconcile-btn"
              onClick={() => {
                onOpenChange(false);
                onOpenReconcile();
              }}
              className="w-full min-h-[44px] text-xs font-semibold"
            >
              <Scale className="h-3.5 w-3.5" />
              {pick("Cập nhật số dư thực tế", "Update wallet balance")}
            </Button>
          </section>

          {/* 3. EMAIL TỰ ĐỘNG */}
          <section data-testid="settings-section-email">
            <AutoForwardSetup
              token={token}
              user={user}
              onUserUpdated={onUserUpdated}
              onToast={onToast}
            />
          </section>

          {/* 4. HIỂN THỊ & TÀI KHOẢN */}
          <section
            data-testid="settings-section-display"
            className="space-y-3.5 rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-4"
          >
            <h3 className="text-xs font-mono font-semibold uppercase tracking-[0.12em] text-[var(--fg-primary)]">
              {pick("Hiển thị & Tài khoản", "Display & Account")}
            </h3>

            {/* Language */}
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs font-medium text-[var(--fg-secondary)]">
                {pick("Ngôn ngữ", "Language")}
              </span>
              <div className="inline-flex rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-0.5">
                {(["vi", "en"] as const).map((code) => (
                  <button
                    key={code}
                    type="button"
                    onClick={() => setLang(code)}
                    data-testid={`settings-lang-${code}`}
                    className={cn(
                      "min-h-[44px] min-w-[48px] rounded-full px-3 font-mono text-xs font-medium uppercase transition-colors",
                      lang === code
                        ? "bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                        : "text-[var(--fg-secondary)]"
                    )}
                  >
                    {code}
                  </button>
                ))}
              </div>
            </div>

            {/* Base Currency */}
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs font-medium text-[var(--fg-secondary)]">
                {pick("Đơn vị tiền gốc", "Display currency")}
              </span>
              <button
                type="button"
                disabled={switchingCcy}
                onClick={() => void onSwitchBaseCurrency()}
                data-testid="settings-currency-toggle"
                className="inline-flex min-h-[44px] items-center gap-1 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3.5 font-mono text-xs font-medium transition-colors hover:border-[var(--border-strong)]"
              >
                <span
                  className={
                    baseCurrency === "JPY"
                      ? "font-semibold text-[var(--fg-primary)]"
                      : "text-[var(--fg-muted)]"
                  }
                >
                  JPY
                </span>
                <span className="text-[var(--border-strong)]">/</span>
                <span
                  className={
                    baseCurrency === "VND"
                      ? "font-semibold text-[var(--fg-primary)]"
                      : "text-[var(--fg-muted)]"
                  }
                >
                  VND
                </span>
              </button>
            </div>

            {/* Light / Dark Theme */}
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs font-medium text-[var(--fg-secondary)]">
                {pick("Giao diện", "Appearance")}
              </span>
              <button
                type="button"
                onClick={onToggleTheme}
                data-testid="settings-theme-toggle"
                className="inline-flex min-h-[44px] items-center gap-2 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3.5 text-xs font-medium text-[var(--fg-primary)] transition-colors hover:border-[var(--border-strong)]"
              >
                {darkMode ? <Sun className="h-3.5 w-3.5" /> : <Moon className="h-3.5 w-3.5" />}
                <span>{darkMode ? pick("Chế độ Tối", "Dark") : pick("Chế độ Sáng", "Light")}</span>
              </button>
            </div>

            {/* Guest Claim Email */}
            {isGuest && (
              <form
                onSubmit={handleClaimEmail}
                className="space-y-2 border-t border-[var(--border-hairline)] pt-3"
              >
                <div className="flex items-center gap-1.5 text-xs font-medium text-[var(--fg-primary)]">
                  <Mail className="h-3.5 w-3.5 text-[var(--accent-safe)]" />
                  <span>
                    {pick("Gắn email để không mất dữ liệu", "Link email to keep your data")}
                  </span>
                </div>
                <div className="flex items-center gap-2">
                  <Input
                    type="email"
                    required
                    value={claimEmailInput}
                    onChange={(e) => setClaimEmailInput(e.target.value)}
                    placeholder={pick("ban@example.com", "you@example.com")}
                    data-testid="settings-claim-email-input"
                  />
                  <Button
                    type="submit"
                    size="sm"
                    disabled={claimingEmail || !claimEmailInput.trim()}
                    className="min-h-[44px] shrink-0 text-xs font-semibold"
                  >
                    {claimingEmail ? "..." : pick("Lưu", "Save")}
                  </Button>
                </div>
              </form>
            )}

            {/* Sign Out */}
            <div className="border-t border-[var(--border-hairline)] pt-3">
              <Button
                type="button"
                variant="outline"
                data-testid="settings-signout-btn"
                onClick={() => {
                  onOpenChange(false);
                  onSignOut();
                }}
                className="w-full min-h-[44px] text-xs font-medium text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
              >
                <LogOut className="h-3.5 w-3.5" />
                {isSandbox
                  ? pick("Thoát bản Demo", "Exit Demo")
                  : pick("Đăng xuất", "Sign out")}
              </Button>
            </div>
          </section>
        </div>
      </DrawerContent>
    </Drawer>
  );
}
