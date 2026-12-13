"use client";

import React, { useMemo, useState } from "react";
import { Scale, Check, ArrowRight, Plus } from "lucide-react";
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
import { createAccount, reconcileAccount } from "@/lib/api";
import { formatMoney, toNumeric } from "@/lib/format";
import { localizeAccountType, useI18n } from "@/lib/i18n";
import type { AccountItem, ReconciliationResult } from "@/lib/types";
import { cn } from "@/lib/utils";

interface ReconcileSheetProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  token: string;
  baseCurrency: string;
  accounts: AccountItem[];
  onReconciled: (result: ReconciliationResult) => void;
  onAccountCreated?: (acct: AccountItem) => void;
}

export function ReconcileSheet({
  open,
  onOpenChange,
  token,
  baseCurrency,
  accounts,
  onReconciled,
  onAccountCreated,
}: ReconcileSheetProps) {
  const { lang, pick } = useI18n();
  const liquidAccounts = useMemo(
    () => accounts.filter((a) => a.account_type !== "credit_card"),
    [accounts]
  );

  const [selectedId, setSelectedId] = useState<string>("");
  const [actualInput, setActualInput] = useState<string>("");
  const [note, setNote] = useState<string>("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [newName, setNewName] = useState<string>(
    baseCurrency.toUpperCase() === "VND" ? "VCB" : "MUFG"
  );
  const [newBalance, setNewBalance] = useState<string>("");

  const activeAccount = useMemo(() => {
    const found = liquidAccounts.find((a) => a.id === selectedId);
    return found ?? liquidAccounts[0] ?? null;
  }, [liquidAccounts, selectedId]);

  const handleSelectAccount = (acct: AccountItem) => {
    setSelectedId(acct.id);
    setActualInput(String(Math.round(toNumeric(acct.current_balance))));
    setError(null);
  };

  React.useEffect(() => {
    if (open && liquidAccounts.length === 0) {
      setNewName(baseCurrency.toUpperCase() === "VND" ? "VCB" : "MUFG");
      setError(null);
      return;
    }
    if (open && liquidAccounts.length > 0 && !activeAccount) {
      handleSelectAccount(liquidAccounts[0]);
    } else if (open && activeAccount && actualInput === "") {
      setActualInput(String(Math.round(toNumeric(activeAccount.current_balance))));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, liquidAccounts, baseCurrency]);

  const prevBal = activeAccount ? toNumeric(activeAccount.current_balance) : 0;
  const parsedActual = actualInput.trim() === "" ? prevBal : toNumeric(actualInput);
  const drift = parsedActual - prevBal;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!activeAccount) return;
    const cleaned = actualInput.replace(/,/g, "").trim();
    if (!cleaned || Number.isNaN(Number(cleaned))) {
      setError(pick("Vui lòng nhập số dư hợp lệ.", "Please enter a valid numeric balance."));
      return;
    }

    setSubmitting(true);
    setError(null);
    try {
      const res = await reconcileAccount(token, activeAccount.id, {
        actual_balance: cleaned,
        note: note.trim() || undefined,
      });
      onReconciled(res);
      setNote("");
      onOpenChange(false);
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : pick("Không thể cập nhật số dư.", "Could not update balance.")
      );
    } finally {
      setSubmitting(false);
    }
  };

  const handleCreateStarterAccount = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleanName = newName.trim();
    const cleanedBal = newBalance.replace(/,/g, "").trim() || "0";
    if (!cleanName || Number.isNaN(Number(cleanedBal))) {
      setError(
        pick(
          "Vui lòng nhập tên ví và số dư hợp lệ.",
          "Enter a wallet name and valid numeric balance."
        )
      );
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      const lower = cleanName.toLowerCase();
      const accountType =
        lower.includes("cash") || lower.includes("tiền mặt")
          ? "cash"
          : lower.includes("paypay") || lower.includes("momo") || lower.includes("pasmo")
            ? "e_wallet"
            : "bank";
      const created = await createAccount(token, {
        name: cleanName,
        institution: cleanName,
        currency: baseCurrency.toUpperCase(),
        account_type: accountType,
        current_balance: cleanedBal,
      });
      onAccountCreated?.(created);
      setNewBalance("");
      onOpenChange(false);
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : pick("Không thể thêm ví.", "Could not add wallet.")
      );
    } finally {
      setSubmitting(false);
    }
  };

  const starterPresets =
    baseCurrency.toUpperCase() === "VND"
      ? ["VCB", "MoMo", pick("Tiền mặt", "Cash"), "MUFG", "PayPay"]
      : ["MUFG", "PayPay", "PASMO", pick("Tiền mặt", "Cash"), "VCB"];

  return (
    <Drawer open={open} onOpenChange={onOpenChange}>
      <DrawerContent>
        <DrawerHeader className="pb-3">
          <div className="flex items-center gap-2">
            <Scale className="h-4 w-4 text-[var(--fg-secondary)]" />
            <span className="micro-label">
              {pick("CẬP NHẬT SỐ DƯ", "BALANCE UPDATE")}
            </span>
          </div>
          <DrawerTitle>
            {liquidAccounts.length === 0
              ? pick("Thêm số dư ví đầu tiên", "Add your first wallet balance")
              : pick("Cập nhật số dư thực tế", "Update account balance")}
          </DrawerTitle>
          <DrawerDescription>
            {liquidAccounts.length === 0
              ? pick(
                  "Nhập số dư của 1 ví hoặc tài khoản để AnFlow tính số tiền có thể tiêu an toàn mỗi ngày.",
                  "Add one wallet or bank balance so AnFlow can calculate your daily safe-to-spend limit."
                )
              : pick(
                  "Quên ghi tiền mặt hay tiêu vặt? Chỉ cần nhập số tiền đang có, AnFlow tự cân bằng nhẹ nhàng.",
                  "Forgot a few cash expenses? Enter your real balance and AnFlow gently adjusts without breaking categories."
                )}
          </DrawerDescription>
        </DrawerHeader>

        {liquidAccounts.length === 0 ? (
          <form onSubmit={handleCreateStarterAccount} className="space-y-4">
            <div className="flex flex-wrap gap-1.5">
              {starterPresets.map((preset) => (
                <button
                  key={preset}
                  type="button"
                  onClick={() => setNewName(preset)}
                  className={cn(
                    "min-h-[44px] rounded-full border px-3.5 text-xs font-medium transition-colors",
                    newName === preset
                      ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                      : "border-[var(--border-hairline)] bg-[var(--bg-elevated)] text-[var(--fg-secondary)]"
                  )}
                >
                  {preset}
                </button>
              ))}
            </div>

            <div className="space-y-1.5">
              <label
                htmlFor="reconcile-new-wallet-name"
                className="block text-xs font-medium text-[var(--fg-secondary)]"
              >
                {pick("Tên ví / ngân hàng", "Wallet name")}
              </label>
              <Input
                id="reconcile-new-wallet-name"
                value={newName}
                onChange={(e) => setNewName(e.target.value)}
                placeholder={pick("VD: MUFG, PayPay, VCB", "e.g. MUFG, PayPay, VCB")}
              />
            </div>

            <div className="space-y-1.5">
              <label
                htmlFor="reconcile-new-wallet-bal"
                className="block text-xs font-medium text-[var(--fg-secondary)]"
              >
                {pick(
                  `Số dư hiện tại (${baseCurrency.toUpperCase()})`,
                  `Current balance (${baseCurrency.toUpperCase()})`
                )}
              </label>
              <Input
                id="reconcile-new-wallet-bal"
                inputMode="numeric"
                value={newBalance}
                onChange={(e) => setNewBalance(e.target.value.replace(/[^\d.,]/g, ""))}
                placeholder={baseCurrency.toUpperCase() === "VND" ? "15,000,000" : "200,000"}
                className="font-mono text-lg font-medium tabular-nums"
              />
            </div>

            {error && (
              <p className="rounded-[10px] border border-[var(--accent-warn)]/40 bg-[var(--accent-warn-soft)] px-3 py-2 text-xs text-[var(--accent-warn)]">
                {error}
              </p>
            )}

            <div className="flex items-center gap-2.5 pt-1">
              <Button
                type="button"
                variant="outline"
                className="flex-1"
                onClick={() => onOpenChange(false)}
              >
                {pick("Đóng", "Cancel")}
              </Button>
              <Button type="submit" className="flex-1" disabled={submitting}>
                <Plus className="h-4 w-4" />
                {submitting
                  ? pick("Đang thêm...", "Saving...")
                  : pick("Lưu ví", "Save Wallet")}
              </Button>
            </div>
          </form>
        ) : (
          <form onSubmit={handleSubmit} className="space-y-3.5">
            {/* Compact 1-Row Horizontally Scrollable Account Chip Strip (keeps form above the fold on 390x844!) */}
            <div className="space-y-1.5">
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs font-medium text-[var(--fg-secondary)]">
                  {pick("Chọn tài khoản / ví", "Choose wallet")}
                </span>
                {activeAccount && (
                  <span className="text-[11px] text-[var(--fg-muted)]">
                    {localizeAccountType(activeAccount.account_type, lang)} ·{" "}
                    {activeAccount.currency}
                  </span>
                )}
              </div>

              <div className="relative">
                <div
                  data-testid="reconcile-account-strip"
                  className="flex gap-2 overflow-x-auto pb-1 pr-6 no-scrollbar"
                >
                  {liquidAccounts.map((acct) => {
                    const isSelected = activeAccount?.id === acct.id;
                    return (
                      <button
                        key={acct.id}
                        type="button"
                        onClick={() => handleSelectAccount(acct)}
                        className={cn(
                          "flex min-h-[48px] shrink-0 flex-col justify-center rounded-[12px] border px-3 py-1.5 text-left transition-colors",
                          isSelected
                            ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                            : "border-[var(--border-hairline)] bg-[var(--bg-elevated)] text-[var(--fg-primary)] hover:border-[var(--border-strong)]"
                        )}
                      >
                        <span className="max-w-[136px] truncate text-xs font-semibold leading-tight">
                          {acct.name}
                        </span>
                        <span
                          className={cn(
                            "money-num mt-0.5 text-[11px] leading-tight",
                            isSelected ? "opacity-80" : "text-[var(--fg-muted)]"
                          )}
                        >
                          {formatMoney(acct.current_balance, acct.currency, { compact: true })}
                        </span>
                      </button>
                    );
                  })}
                </div>
                <div
                  aria-hidden="true"
                  className="pointer-events-none absolute inset-y-0 right-0 w-6 bg-gradient-to-l from-[var(--bg-surface)] to-transparent"
                />
              </div>
            </div>

            {activeAccount && (
              <>
                {/* Actual balance input */}
                <div className="space-y-1.5">
                  <div className="flex items-center justify-between gap-2">
                    <label
                      htmlFor="reconcile-actual-input"
                      className="text-xs font-medium text-[var(--fg-secondary)]"
                    >
                      {pick(
                        `Số dư thực tế (${activeAccount.currency})`,
                        `Actual balance (${activeAccount.currency})`
                      )}
                    </label>
                    <span className="money-num text-xs text-[var(--fg-muted)]">
                      {pick("Hiện tại:", "Current:")}{" "}
                      {formatMoney(prevBal, activeAccount.currency)}
                    </span>
                  </div>
                  <Input
                    id="reconcile-actual-input"
                    inputMode="decimal"
                    value={actualInput}
                    onChange={(e) => setActualInput(e.target.value)}
                    placeholder={pick("Nhập số dư thực tế", "Enter actual balance")}
                    className="font-mono text-lg font-medium tabular-nums"
                  />
                </div>

                {/* Calm Expected Difference Preview */}
                <div className="rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-3.5 py-3">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-medium text-[var(--fg-secondary)]">
                      {pick("Chênh lệch dự kiến", "Expected difference")}
                    </span>
                    <Badge variant={drift === 0 ? "safe" : "default"}>
                      {drift === 0
                        ? pick("Đã khớp", "In sync")
                        : pick("Điều chỉnh số dư", "Balance adjustment")}
                    </Badge>
                  </div>
                  <div className="mt-2 flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2 font-mono text-xs text-[var(--fg-secondary)]">
                      <span className="money-num">
                        {formatMoney(prevBal, activeAccount.currency)}
                      </span>
                      <ArrowRight className="h-3.5 w-3.5 text-[var(--fg-muted)]" />
                      <span className="money-num font-semibold text-[var(--fg-primary)]">
                        {formatMoney(parsedActual, activeAccount.currency)}
                      </span>
                    </div>
                    <span
                      className={cn(
                        "money-num text-sm font-semibold",
                        drift >= 0 ? "text-[var(--accent-safe)]" : "text-[var(--fg-primary)]"
                      )}
                    >
                      {formatMoney(drift, activeAccount.currency, { signed: true })}
                    </span>
                  </div>
                </div>

                {/* Compact optional note */}
                <div className="space-y-1">
                  <label
                    htmlFor="reconcile-note"
                    className="text-xs font-medium text-[var(--fg-secondary)]"
                  >
                    {pick("Ghi chú (không bắt buộc)", "Note (optional)")}
                  </label>
                  <Input
                    id="reconcile-note"
                    value={note}
                    onChange={(e) => setNote(e.target.value)}
                    placeholder={pick(
                      "VD: Ăn vặt tiền mặt cuối tuần",
                      "e.g. Weekend cash snacks"
                    )}
                  />
                </div>
              </>
            )}

            {error && (
              <p className="rounded-[10px] border border-[var(--accent-warn)]/40 bg-[var(--accent-warn-soft)] px-3 py-2 text-xs text-[var(--accent-warn)]">
                {error}
              </p>
            )}

            <div className="flex items-center gap-2.5 pt-1">
              <Button
                type="button"
                variant="outline"
                className="flex-1"
                onClick={() => onOpenChange(false)}
              >
                {pick("Đóng", "Cancel")}
              </Button>
              <Button
                type="submit"
                data-testid="reconcile-confirm-btn"
                className="flex-1"
                disabled={submitting || !activeAccount}
              >
                <Check className="h-4 w-4" />
                {submitting
                  ? pick("Đang lưu...", "Updating...")
                  : pick("Xác nhận số dư", "Confirm balance")}
              </Button>
            </div>
          </form>
        )}
      </DrawerContent>
    </Drawer>
  );
}
