"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  Activity,
  LogOut,
  Moon,
  PlusCircle,
  Sparkles,
  Sun,
} from "lucide-react";
import { LandingEntry } from "@/components/screens/LandingEntry";
import { FlowScreen } from "@/components/screens/FlowScreen";
import { CaptureScreen } from "@/components/screens/CaptureScreen";
import { AnalystScreen } from "@/components/screens/AnalystScreen";
import { ReconcileSheet } from "@/components/sheets/ReconcileSheet";
import { TransactionDetailSheet } from "@/components/sheets/TransactionDetailSheet";
import { ParseErrorReportSheet } from "@/components/sheets/ParseErrorReportSheet";
import { QuickCaptureSheet } from "@/components/sheets/QuickCaptureSheet";
import { VoiceCaptureSheet } from "@/components/sheets/VoiceCaptureSheet";
import { AiTelemetryDrawer } from "@/components/sheets/AiTelemetryDrawer";
import { MonoToastStack, type ToastMessage } from "@/components/ui/toast";
import {
  dismissAlert,
  getAccounts,
  getAlerts,
  getCategories,
  getFxRate,
  getMe,
  getPendingHitl,
  getSafeToSpend,
  getTransactions,
  updateMe,
} from "@/lib/api";
import { toNumeric } from "@/lib/format";
import type {
  AccountItem,
  AuthTokenResponse,
  CategoryItem,
  HITLFeedbackResult,
  IngestResult,
  OnboardingResponse,
  ParseErrorReportResponse,
  PendingHITLItem,
  ProactiveAlertItem,
  ReconciliationResult,
  SafeToSpendResult,
  SandboxStartResponse,
  TransactionItem,
  UserProfile,
} from "@/lib/types";
import { cn } from "@/lib/utils";

type TabKey = "flow" | "capture" | "analyst";

const STORAGE_TOKEN_KEY = "anflow_token_v3";
const STORAGE_MODE_KEY = "anflow_mode_v3";
const STORAGE_THEME_KEY = "anflow_theme_v3";

export function AppShell() {
  const [darkMode, setDarkMode] = useState(false);
  const [token, setToken] = useState<string | null>(null);
  const [mode, setMode] = useState<"user" | "sandbox">("sandbox");
  const [user, setUser] = useState<UserProfile | null>(null);
  const [bootstrapping, setBootstrapping] = useState(true);

  const [activeTab, setActiveTab] = useState<TabKey>("flow");
  const [switchingCcy, setSwitchingCcy] = useState(false);

  // Core data state
  const [safeToSpend, setSafeToSpend] = useState<SafeToSpendResult | null>(null);
  const [transactions, setTransactions] = useState<TransactionItem[]>([]);
  const [accounts, setAccounts] = useState<AccountItem[]>([]);
  const [categories, setCategories] = useState<CategoryItem[]>([]);
  const [pendingHitl, setPendingHitl] = useState<PendingHITLItem[]>([]);
  const [alerts, setAlerts] = useState<ProactiveAlertItem[]>([]);
  const [jpyToVndRate, setJpyToVndRate] = useState<number>(168);

  // Sheets & Drawers (vaul)
  const [reconcileOpen, setReconcileOpen] = useState(false);
  const [quickCaptureOpen, setQuickCaptureOpen] = useState(false);
  const [voiceOpen, setVoiceOpen] = useState(false);
  const [telemetryOpen, setTelemetryOpen] = useState(false);
  const [detailTx, setDetailTx] = useState<TransactionItem | null>(null);
  const [parseErrorTx, setParseErrorTx] = useState<TransactionItem | null>(null);

  // Cross-tab Analyst jump question & Auto-Forward deep link
  const [pendingAnalystQuestion, setPendingAnalystQuestion] = useState<string | null>(
    null
  );
  const [autoExpandAutoForward, setAutoExpandAutoForward] = useState(false);

  // Minimal monospace toast queue
  const [toasts, setToasts] = useState<ToastMessage[]>([]);

  const pushToast = useCallback(
    (text: string, tone: "safe" | "neutral" | "warn" = "neutral") => {
      const id = `${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
      setToasts((prev) => [...prev.slice(-2), { id, text, tone }]);
      setTimeout(() => {
        setToasts((prev) => prev.filter((t) => t.id !== id));
      }, 3400);
    },
    []
  );

  const dismissToast = useCallback((id: string) => {
    setToasts((prev) => prev.filter((t) => t.id !== id));
  }, []);

  // Theme initialization
  useEffect(() => {
    const saved = window.localStorage.getItem(STORAGE_THEME_KEY);
    const isDark = saved === "dark";
    setDarkMode(isDark);
    document.documentElement.classList.toggle("dark", isDark);
  }, []);

  const toggleTheme = useCallback(() => {
    setDarkMode((prev) => {
      const next = !prev;
      document.documentElement.classList.toggle("dark", next);
      window.localStorage.setItem(STORAGE_THEME_KEY, next ? "dark" : "light");
      return next;
    });
  }, []);

  const refreshWorkspace = useCallback(async (authToken: string) => {
    const [stsRes, txRes, acctRes, catRes, hitlRes, alertRes, fxRes] =
      await Promise.all([
        getSafeToSpend(authToken),
        getTransactions(authToken, 150),
        getAccounts(authToken),
        getCategories(authToken),
        getPendingHitl(authToken),
        getAlerts(authToken),
        getFxRate(authToken, "JPY", "VND").catch(() => null),
      ]);

    setSafeToSpend(stsRes);
    setTransactions(txRes);
    setAccounts(acctRes);
    setCategories(catRes);
    setPendingHitl(hitlRes);
    setAlerts(alertRes);
    if (fxRes) {
      const r = toNumeric(fxRes.rate);
      if (r > 0) setJpyToVndRate(r);
    }
  }, []);

  // Restore saved session if still valid
  useEffect(() => {
    const restore = async () => {
      try {
        const savedToken = window.sessionStorage.getItem(STORAGE_TOKEN_KEY);
        const savedMode = window.sessionStorage.getItem(STORAGE_MODE_KEY);
        if (!savedToken) {
          setBootstrapping(false);
          return;
        }
        const profile = await getMe(savedToken);
        setToken(savedToken);
        setMode(savedMode === "user" ? "user" : "sandbox");
        setUser(profile);
        await refreshWorkspace(savedToken);
      } catch {
        window.sessionStorage.removeItem(STORAGE_TOKEN_KEY);
        window.sessionStorage.removeItem(STORAGE_MODE_KEY);
      } finally {
        setBootstrapping(false);
      }
    };
    void restore();
  }, [refreshWorkspace]);

  const handleAuthenticated = async (
    auth: AuthTokenResponse | SandboxStartResponse
  ) => {
    window.sessionStorage.setItem(STORAGE_TOKEN_KEY, auth.access_token);
    window.sessionStorage.setItem(STORAGE_MODE_KEY, auth.mode);
    setToken(auth.access_token);
    setMode(auth.mode);
    setUser(auth.user);
    setActiveTab("flow");
    await refreshWorkspace(auth.access_token);
    if ("seeded" in auth) {
      pushToast(
        `SANDBOX READY · ${auth.seeded.transactions_count} TX · ${auth.seeded.pending_hitl_count} HITL`,
        "safe"
      );
    }
  };

  const handleSignOut = () => {
    window.sessionStorage.removeItem(STORAGE_TOKEN_KEY);
    window.sessionStorage.removeItem(STORAGE_MODE_KEY);
    setToken(null);
    setUser(null);
    setSafeToSpend(null);
    setTransactions([]);
    setAccounts([]);
    setPendingHitl([]);
    setAlerts([]);
    setQuickCaptureOpen(false);
    setVoiceOpen(false);
    setReconcileOpen(false);
    setTelemetryOpen(false);
    setAutoExpandAutoForward(false);
  };

  const handleSwitchBaseCurrency = async () => {
    if (!token || !user || switchingCcy) return;
    const currentCcy = user.base_currency.toUpperCase();
    const nextCcy = currentCcy === "JPY" ? "VND" : "JPY";
    setSwitchingCcy(true);

    try {
      // Scale savings target cleanly so Safe-to-Spend stays consistent across JPY <-> VND
      const currentTarget = toNumeric(
        String(user.settings_json?.monthly_savings_target ?? "0")
      );
      let nextTarget: string | undefined;
      if (currentTarget > 0) {
        const convertedTarget =
          currentCcy === "JPY" && nextCcy === "VND"
            ? Math.round(currentTarget * jpyToVndRate)
            : currentCcy === "VND" && nextCcy === "JPY"
              ? Math.round(currentTarget / jpyToVndRate)
              : currentTarget;
        nextTarget = String(convertedTarget);
      }

      const updated = await updateMe(token, {
        base_currency: nextCcy,
        monthly_savings_target: nextTarget,
      });
      setUser(updated);
      const sts = await getSafeToSpend(token);
      setSafeToSpend(sts);
      pushToast(`BASE CURRENCY · ${nextCcy}`, "neutral");
    } catch (err) {
      pushToast(
        err instanceof Error ? err.message.toUpperCase() : "SWITCH FAILED",
        "warn"
      );
    } finally {
      setSwitchingCcy(false);
    }
  };

  const handleReconciled = async (res: ReconciliationResult) => {
    if (!token) return;
    await refreshWorkspace(token);
    pushToast(
      `RECONCILED · ${res.account_name.toUpperCase()}`,
      "safe"
    );
  };

  const handleTransactionUpdated = async (updated: TransactionItem) => {
    setTransactions((prev) =>
      prev.map((tx) => (tx.id === updated.id ? updated : tx))
    );
    setDetailTx(updated);
    pushToast("CATEGORY UPDATED", "safe");
  };

  const handleParseErrorReported = (res: ParseErrorReportResponse) => {
    pushToast(
      `REDACTED REPORT #${res.aggregate_report_count} LOGGED`,
      "safe"
    );
  };

  const handleIngestSuccess = async (res: IngestResult, label: string) => {
    if (!token) return;
    await refreshWorkspace(token);
    pushToast(
      `${label} · +${res.transactions_created} TX · ${res.telemetry.latency_ms}MS`,
      "safe"
    );
  };

  const handleHitlConfirmed = async (txId: string, res: HITLFeedbackResult) => {
    setPendingHitl((prev) => prev.filter((item) => item.id !== txId));
    if (token) {
      await refreshWorkspace(token);
    }
    if (res.rule_suggestion?.should_suggest) {
      pushToast("MEMORY UPDATED · $0 USER RULE READY", "safe");
    } else {
      pushToast("MEMORY UPDATED · PGVECTOR LEARNED", "safe");
    }
  };

  const handleDismissAlert = async (alertId: string) => {
    if (!token) return;
    setAlerts((prev) => prev.filter((a) => a.id !== alertId));
    try {
      await dismissAlert(token, alertId);
    } catch {
      // ignore non-fatal dismiss error
    }
  };

  const handleJumpToAnalyst = (question?: string) => {
    if (question) {
      setPendingAnalystQuestion(question);
    }
    setActiveTab("analyst");
  };

  const handleOpenAutoForward = () => {
    setAutoExpandAutoForward(true);
    setActiveTab("analyst");
  };

  const handleOnboardingCompleted = (
    res: OnboardingResponse,
    nextAction: "screenshot" | "voice" | "skip"
  ) => {
    setUser(res.user);
    setAccounts(res.accounts);
    setSafeToSpend(res.safe_to_spend);
    if (nextAction === "screenshot") {
      setQuickCaptureOpen(true);
      pushToast(`SETUP COMPLETE · ${res.user.base_currency} READY`, "safe");
    } else if (nextAction === "voice") {
      setVoiceOpen(true);
      pushToast(`SETUP COMPLETE · ${res.user.base_currency} READY`, "safe");
    } else {
      pushToast(`SAFE TO SPEND READY · ${res.user.base_currency}`, "safe");
    }
  };

  const handleAccountCreated = async (acct: AccountItem) => {
    if (!token) return;
    await refreshWorkspace(token);
    pushToast(`WALLET ADDED · ${acct.name.toUpperCase()}`, "safe");
  };

  if (bootstrapping) {
    return (
      <div className="flex min-h-dvh items-center justify-center bg-[var(--bg-canvas)]">
        <div className="flex items-center gap-2.5 font-mono text-xs uppercase tracking-[0.18em] text-[var(--fg-muted)]">
          <span className="h-2 w-2 rounded-full bg-[var(--accent-safe)] animate-signal-dot" />
          ANFLOW
        </div>
      </div>
    );
  }

  if (!token || !user) {
    return (
      <LandingEntry
        darkMode={darkMode}
        onToggleTheme={toggleTheme}
        onAuthenticated={(auth) => void handleAuthenticated(auth)}
      />
    );
  }

  const baseCurrency = user.base_currency.toUpperCase();
  const isSandbox = mode === "sandbox";

  return (
    <div className="min-h-dvh bg-[var(--bg-canvas)] text-[var(--fg-primary)]">
      {/* TOP MINIMAL HEADER (Nothing OS Swiss Hairline) */}
      <header className="sticky top-0 z-30 border-b border-[var(--border-hairline)] bg-[var(--bg-canvas)]/95 backdrop-blur-sm">
        <div className="mx-auto flex h-14 w-full max-w-md items-center justify-between gap-2 px-4 sm:max-w-2xl">
          <div className="flex min-w-0 items-center gap-2">
            <span className="font-mono text-sm font-semibold tracking-[0.18em] text-[var(--fg-primary)]">
              ANFLOW
            </span>
            {isSandbox && (
              <span className="inline-flex items-center gap-1 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-2 py-0.5 font-mono text-[9px] uppercase tracking-[0.12em] text-[var(--fg-secondary)]">
                <span className="h-1.5 w-1.5 rounded-full bg-[var(--accent-safe)]" />
                SANDBOX
              </span>
            )}
          </div>

          <div className="flex shrink-0 items-center gap-1.5">
            {/* Base Currency Toggle Pill: JPY / VND */}
            <button
              type="button"
              onClick={() => void handleSwitchBaseCurrency()}
              disabled={switchingCcy}
              data-testid="currency-toggle-btn"
              aria-label="Switch base currency between JPY and VND"
              className="flex min-h-[44px] items-center gap-1 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3 font-mono text-[11px] font-medium tracking-[0.1em] transition-colors hover:border-[var(--border-strong)]"
            >
              <span
                className={
                  baseCurrency === "JPY"
                    ? "text-[var(--fg-primary)] font-semibold"
                    : "text-[var(--fg-muted)]"
                }
              >
                JPY
              </span>
              <span className="text-[var(--border-strong)]">/</span>
              <span
                className={
                  baseCurrency === "VND"
                    ? "text-[var(--fg-primary)] font-semibold"
                    : "text-[var(--fg-muted)]"
                }
              >
                VND
              </span>
            </button>

            {/* Dark / Light Mode Toggle */}
            <button
              type="button"
              onClick={toggleTheme}
              data-testid="theme-toggle-btn"
              aria-label="Toggle dark mode"
              className="flex min-h-[44px] min-w-[44px] items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-secondary)] hover:border-[var(--border-strong)] hover:text-[var(--fg-primary)]"
            >
              {darkMode ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
            </button>

            {/* Sign Out / Exit Sandbox */}
            <button
              type="button"
              onClick={handleSignOut}
              aria-label="Exit session"
              title="Exit session"
              className="flex min-h-[44px] min-w-[44px] items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-secondary)] hover:border-[var(--border-strong)] hover:text-[var(--fg-primary)]"
            >
              <LogOut className="h-4 w-4" />
            </button>
          </div>
        </div>
      </header>

      {/* MAIN CONTENT SHELL (Mobile max-w-md -> Desktop max-w-2xl) */}
      <main className="mx-auto w-full max-w-md px-4 pt-5 pb-[calc(env(safe-area-inset-bottom)+7.5rem)] sm:max-w-2xl">
        {activeTab === "flow" && (
          <FlowScreen
            token={token}
            user={user}
            isSandbox={isSandbox}
            safeToSpend={safeToSpend}
            transactions={transactions}
            accounts={accounts}
            alerts={alerts}
            baseCurrency={baseCurrency}
            jpyToVndRate={jpyToVndRate}
            onOnboardingCompleted={handleOnboardingCompleted}
            onOpenReconcile={() => setReconcileOpen(true)}
            onOpenQuickCapture={() => setQuickCaptureOpen(true)}
            onOpenVoiceSheet={() => setVoiceOpen(true)}
            onOpenAutoForward={handleOpenAutoForward}
            onSelectTransaction={(tx) => setDetailTx(tx)}
            onDismissAlert={(id) => void handleDismissAlert(id)}
            onJumpToAnalyst={handleJumpToAnalyst}
            onToast={pushToast}
          />
        )}

        {activeTab === "capture" && (
          <CaptureScreen
            token={token}
            isSandbox={isSandbox}
            baseCurrency={baseCurrency}
            jpyToVndRate={jpyToVndRate}
            pendingHitl={pendingHitl}
            categories={categories}
            onOpenVoiceSheet={() => setVoiceOpen(true)}
            onIngestSuccess={(res, label) => void handleIngestSuccess(res, label)}
            onHitlConfirmed={(txId, res) => void handleHitlConfirmed(txId, res)}
            onToast={pushToast}
          />
        )}

        {activeTab === "analyst" && (
          <AnalystScreen
            token={token}
            user={user}
            baseCurrency={baseCurrency}
            pendingQuestion={pendingAnalystQuestion}
            onPendingQuestionConsumed={() => setPendingAnalystQuestion(null)}
            autoExpandAutoForward={autoExpandAutoForward}
            onAutoForwardConsumed={() => setAutoExpandAutoForward(false)}
            onUserUpdated={(updated) => setUser(updated)}
            onToast={pushToast}
          />
        )}
      </main>

      {/* FLOATING `AI TELEMETRY` PILL (Recruiter Sandbox Showcase Trigger) */}
      {isSandbox && (
        <div className="pointer-events-none fixed inset-x-0 bottom-[calc(env(safe-area-inset-bottom)+4.85rem)] z-30 mx-auto flex max-w-md justify-end px-4 sm:max-w-2xl">
          <button
            type="button"
            onClick={() => setTelemetryOpen(true)}
            data-testid="ai-telemetry-pill"
            className="pointer-events-auto inline-flex min-h-[44px] items-center gap-2 rounded-full border border-[var(--border-strong)] bg-[var(--bg-surface)] px-3.5 font-mono text-[10px] font-semibold uppercase tracking-[0.14em] text-[var(--fg-primary)] transition-colors hover:border-[var(--fg-primary)]"
          >
            <span className="h-2 w-2 rounded-full bg-[var(--accent-signal)] animate-signal-dot" />
            AI TELEMETRY
          </button>
        </div>
      )}

      {/* MONOSPACE TOASTS */}
      <MonoToastStack toasts={toasts} onDismiss={dismissToast} />

      {/* FIXED 3-TAB BOTTOM NAVIGATION (Strictly 3 Core Screens) */}
      <nav
        aria-label="Primary Navigation"
        className="fixed inset-x-0 bottom-0 z-30 border-t border-[var(--border-hairline)] bg-[var(--bg-surface)]/95 backdrop-blur-sm pb-[env(safe-area-inset-bottom)]"
      >
        <div className="mx-auto grid h-16 w-full max-w-md grid-cols-3 px-2 sm:max-w-2xl">
          <button
            type="button"
            onClick={() => setActiveTab("flow")}
            data-testid="nav-tab-flow"
            className={cn(
              "flex min-h-[44px] flex-col items-center justify-center gap-1 transition-colors focus:outline-none focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-[var(--fg-primary)]",
              activeTab === "flow"
                ? "text-[var(--fg-primary)]"
                : "text-[var(--fg-muted)] hover:text-[var(--fg-secondary)]"
            )}
          >
            <Activity className="h-5 w-5" />
            <span className="font-mono text-[10px] uppercase tracking-[0.14em]">
              Flow
            </span>
          </button>

          <button
            type="button"
            onClick={() => setActiveTab("capture")}
            data-testid="nav-tab-capture"
            className={cn(
              "relative flex min-h-[44px] flex-col items-center justify-center gap-1 transition-colors focus:outline-none focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-[var(--fg-primary)]",
              activeTab === "capture"
                ? "text-[var(--fg-primary)]"
                : "text-[var(--fg-muted)] hover:text-[var(--fg-secondary)]"
            )}
          >
            <div className="relative">
              <PlusCircle className="h-5 w-5" />
              {pendingHitl.length > 0 && (
                <span
                  data-testid="nav-hitl-badge"
                  className="money-num absolute -top-1.5 -right-3 flex h-4 min-w-[16px] items-center justify-center rounded-full bg-[var(--accent-warn)] px-1 text-[9px] font-bold text-white"
                >
                  {pendingHitl.length}
                </span>
              )}
            </div>
            <span className="font-mono text-[10px] uppercase tracking-[0.14em]">
              Capture
            </span>
          </button>

          <button
            type="button"
            onClick={() => setActiveTab("analyst")}
            data-testid="nav-tab-analyst"
            className={cn(
              "flex min-h-[44px] flex-col items-center justify-center gap-1 transition-colors focus:outline-none focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-[var(--fg-primary)]",
              activeTab === "analyst"
                ? "text-[var(--fg-primary)]"
                : "text-[var(--fg-muted)] hover:text-[var(--fg-secondary)]"
            )}
          >
            <Sparkles className="h-5 w-5" />
            <span className="font-mono text-[10px] uppercase tracking-[0.14em]">
              Analyst
            </span>
          </button>
        </div>
      </nav>

      {/* PHYSICAL MOBILE BOTTOM SHEETS (`vaul`) */}
      <ReconcileSheet
        open={reconcileOpen}
        onOpenChange={setReconcileOpen}
        token={token}
        baseCurrency={baseCurrency}
        accounts={accounts}
        onReconciled={(res) => void handleReconciled(res)}
        onAccountCreated={(acct) => void handleAccountCreated(acct)}
      />

      <QuickCaptureSheet
        open={quickCaptureOpen}
        onOpenChange={setQuickCaptureOpen}
        token={token}
        baseCurrency={baseCurrency}
        onCaptured={(res, label) => handleIngestSuccess(res, label)}
        onSwitchToVoice={() => setVoiceOpen(true)}
      />

      <TransactionDetailSheet
        open={detailTx !== null}
        onOpenChange={(open) => {
          if (!open) setDetailTx(null);
        }}
        token={token}
        transaction={detailTx}
        categories={categories}
        baseCurrency={baseCurrency}
        jpyToVndRate={jpyToVndRate}
        onUpdated={(tx) => void handleTransactionUpdated(tx)}
        onOpenParseError={(tx) => setParseErrorTx(tx)}
      />

      <ParseErrorReportSheet
        open={parseErrorTx !== null}
        onOpenChange={(open) => {
          if (!open) setParseErrorTx(null);
        }}
        token={token}
        transaction={parseErrorTx}
        onReported={handleParseErrorReported}
      />

      <VoiceCaptureSheet
        open={voiceOpen}
        onOpenChange={setVoiceOpen}
        token={token}
        onCaptured={(res) => void handleIngestSuccess(res, "VOICE CAPTURE")}
      />

      <AiTelemetryDrawer
        open={telemetryOpen}
        onOpenChange={setTelemetryOpen}
        token={token}
        onSimulationCompleted={() => {
          if (token) void refreshWorkspace(token);
        }}
      />
    </div>
  );
}
