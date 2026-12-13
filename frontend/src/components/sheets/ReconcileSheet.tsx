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
  const liquidAccounts = useMemo(
    () => accounts.filter((a) => a.account_type !== "credit_card"),
    [accounts]
  );

  const [selectedId, setSelectedId] = useState<string>("");
  const [actualInput, setActualInput] = useState<string>("");
  const [note, setNote] = useState<string>("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Quick-add starter wallet state when user skipped onboarding Step 2 (0 accounts)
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
      setError("Enter a valid numeric balance.");
      return;
    }

    setSubmitting(true);
    setError(null);
    try {
      const res = await reconcileAccount(token, activeAccount.id, {
        actual_balance: cleaned,
        note: note.trim() || "Guilt-free cash/balance check-in",
      });
      onReconciled(res);
      setNote("");
      onOpenChange(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Reconciliation failed");
    } finally {
      setSubmitting(false);
    }
  };

  const handleCreateStarterAccount = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleanName = newName.trim();
    const cleanedBal = newBalance.replace(/,/g, "").trim() || "0";
    if (!cleanName || Number.isNaN(Number(cleanedBal))) {
      setError("Enter a wallet name and valid numeric balance.");
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      const lower = cleanName.toLowerCase();
      const accountType =
        lower.includes("cash")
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
      setError(err instanceof Error ? err.message : "Could not add wallet");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Drawer open={open} onOpenChange={onOpenChange}>
      <DrawerContent>
        <DrawerHeader>
          <div className="flex items-center gap-2">
            <Scale className="h-4 w-4 text-[var(--fg-secondary)]" />
            <span className="micro-label">GUILT-FREE RECONCILIATION</span>
          </div>
          <DrawerTitle>
            {liquidAccounts.length === 0
              ? "Add Your First Wallet Balance"
              : "Reconcile Account Balance"}
          </DrawerTitle>
          <DrawerDescription>
            {liquidAccounts.length === 0
              ? "Set one starting bank or e-wallet balance so AnFlow can compute your daily Safe-to-Spend."
              : "Match your real wallet or bank balance in one step. Unlogged cash drift is logged calmly as an adjustment without breaking spending categories."}
          </DrawerDescription>
        </DrawerHeader>

        {liquidAccounts.length === 0 ? (
          <form onSubmit={handleCreateStarterAccount} className="space-y-4">
            <div className="flex flex-wrap gap-1.5">
              {(baseCurrency.toUpperCase() === "VND"
                ? ["VCB", "MoMo", "Cash", "MUFG", "PayPay"]
                : ["MUFG", "PayPay", "PASMO", "Cash", "VCB"]
              ).map((preset) => (
                <button
                  key={preset}
                  type="button"
                  onClick={() => setNewName(preset)}
                  className={cn(
                    "min-h-[44px] rounded-full border px-3.5 font-mono text-xs transition-colors",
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
              <label htmlFor="reconcile-new-wallet-name" className="micro-label">
                WALLET NAME
              </label>
              <Input
                id="reconcile-new-wallet-name"
                value={newName}
                onChange={(e) => setNewName(e.target.value)}
                placeholder="e.g. MUFG, PayPay, VCB"
              />
            </div>

            <div className="space-y-1.5">
              <label htmlFor="reconcile-new-wallet-bal" className="micro-label">
                CURRENT BALANCE ({baseCurrency.toUpperCase()})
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
              <p className="rounded-[10px] border border-[var(--accent-warn)]/40 bg-[var(--accent-warn-soft)] px-3 py-2 font-mono text-xs text-[var(--accent-warn)]">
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
                Cancel
              </Button>
              <Button type="submit" className="flex-1" disabled={submitting}>
                <Plus className="h-4 w-4" />
                {submitting ? "Adding..." : "Save Wallet"}
              </Button>
            </div>
          </form>
        ) : (
        <form onSubmit={handleSubmit} className="space-y-4">
          {/* Account selector pills */}
          <div className="space-y-2">
            <label className="micro-label block">SELECT ACCOUNT</label>
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              {liquidAccounts.map((acct) => {
                const isSelected = activeAccount?.id === acct.id;
                return (
                  <button
                    key={acct.id}
                    type="button"
                    onClick={() => handleSelectAccount(acct)}
                    className={cn(
                      "flex min-h-[52px] items-center justify-between gap-2 rounded-[12px] border px-3.5 py-2.5 text-left transition-colors",
                      isSelected
                        ? "border-[var(--fg-primary)] bg-[var(--bg-elevated)]"
                        : "border-[var(--border-hairline)] bg-[var(--bg-surface)] hover:border-[var(--border-strong)]"
                    )}
                  >
                    <div className="min-w-0">
                      <p className="truncate text-sm font-medium text-[var(--fg-primary)]">
                        {acct.name}
                      </p>
                      <p className="font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--fg-muted)]">
                        {acct.account_type.replace("_", " ")} · {acct.currency}
                      </p>
                    </div>
                    <span className="money-num text-xs font-medium text-[var(--fg-secondary)]">
                      {formatMoney(acct.current_balance, acct.currency)}
                    </span>
                  </button>
                );
              })}
            </div>
          </div>

          {activeAccount && (
            <>
              {/* Actual balance input */}
              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <label htmlFor="reconcile-actual-input" className="micro-label">
                    ACTUAL BALANCE ({activeAccount.currency})
                  </label>
                  <span className="money-num text-xs text-[var(--fg-muted)]">
                    Current: {formatMoney(prevBal, activeAccount.currency)}
                  </span>
                </div>
                <Input
                  id="reconcile-actual-input"
                  inputMode="decimal"
                  value={actualInput}
                  onChange={(e) => setActualInput(e.target.value)}
                  placeholder="Enter actual balance"
                  className="font-mono text-lg font-medium tabular-nums"
                />
              </div>

              {/* Calm Adjustment Diff Preview */}
              <div className="rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="micro-label">ADJUSTMENT PREVIEW</span>
                  <Badge variant={drift === 0 ? "safe" : "default"}>
                    {drift === 0 ? "IN SYNC" : "UNLOGGED CASH / DRIFT"}
                  </Badge>
                </div>
                <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2">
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

              {/* Optional note */}
              <div className="space-y-1.5">
                <label htmlFor="reconcile-note" className="micro-label">
                  NOTE (OPTIONAL)
                </label>
                <Input
                  id="reconcile-note"
                  value={note}
                  onChange={(e) => setNote(e.target.value)}
                  placeholder="e.g. Weekend cash snacks in Shibuya"
                />
              </div>
            </>
          )}

          {error && (
            <p className="rounded-[10px] border border-[var(--accent-warn)]/40 bg-[var(--accent-warn-soft)] px-3 py-2 font-mono text-xs text-[var(--accent-warn)]">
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
              Cancel
            </Button>
            <Button type="submit" className="flex-1" disabled={submitting || !activeAccount}>
              <Check className="h-4 w-4" />
              {submitting ? "Reconciling..." : "Confirm Balance"}
            </Button>
          </div>
        </form>
        )}
      </DrawerContent>
    </Drawer>
  );
}
