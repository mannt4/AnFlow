"use client";

import React, { useCallback, useEffect, useState } from "react";
import { Activity, Settings, Sparkles } from "lucide-react";
import { LandingEntry } from "@/components/screens/LandingEntry";
import { AdaptiveOnboardingAgent } from "@/components/onboarding/AdaptiveOnboardingAgent";
import { FlowScreen } from "@/components/screens/FlowScreen";
import { AnalystScreen } from "@/components/screens/AnalystScreen";
import { SettingsDrawer } from "@/components/sheets/SettingsDrawer";
import { ReconcileSheet } from "@/components/sheets/ReconcileSheet";
import { TransactionDetailSheet } from "@/components/sheets/TransactionDetailSheet";
import { ParseErrorReportSheet } from "@/components/sheets/ParseErrorReportSheet";
import { AiTelemetryDrawer } from "@/components/sheets/AiTelemetryDrawer";
import { MonoToastStack, type ToastMessage } from "@/components/ui/toast";
import {
  dismissAlert,
  getAccounts,
  getAlerts,
  getCategories,
  getFxRate,
  getMe,
  getObligations,
  getPendingHitl,
  getSafeToSpend,
  getTransactions,
  updateMe,
} from "@/lib/api";
import { toNumeric } from "@/lib/format";
import { useI18n } from "@/lib/i18n";
import type {
  AccountItem,
  AuthTokenResponse,
  CategoryItem,
  ObligationItem,
  OnboardingResponse,
  PendingHITLItem,
  ProactiveAlertItem,
  ReconciliationResult,
  SafeToSpendResult,
  SandboxStartResponse,
  TransactionItem,
  UserProfile,
} from "@/lib/types";
import { cn } from "@/lib/utils";

type TabKey = "analyst" | "flow";

const STORAGE_TOKEN_KEY = "anflow_token_v3";
const STORAGE_MODE_KEY = "anflow_mode_v3";
const STORAGE_THEME_KEY = "anflow_theme_v3";

export function AppShell() {
  const { pick } = useI18n();
  const [darkMode, setDarkMode] = useState(false);
  const [token, setToken] = useState<string | null>(null);
  const [mode, setMode] = useState<"user" | "sandbox">("sandbox");
  const [user, setUser] = useState<UserProfile | null>(null);
  const [bootstrapping, setBootstrapping] = useState(true);

  // AI-First default tab: Tab 1 (`Trợ lí AI`), Tab 2 (`Dòng tiền`)
  const [activeTab, setActiveTab] = useState<TabKey>("analyst");
  const [switchingCcy, setSwitchingCcy] = useState(false);

  // Core workspace state
  const [safeToSpend, setSafeToSpend] = useState<SafeToSpendResult | null>(null);
  const [transactions, setTransactions] = useState<TransactionItem[]>([]);
  const [accounts, setAccounts] = useState<AccountItem[]>([]);
  const [obligations, setObligations] = useState<ObligationItem[]>([]);
  const [categories, setCategories] = useState<CategoryItem[]>([]);
  const [pendingHitl, setPendingHitl] = useState<PendingHITLItem[]>([]);
  const [alerts, setAlerts] = useState<ProactiveAlertItem[]>([]);
  const [jpyToVndRate, setJpyToVndRate] = useState<number>(168);
  const [breakdownRefreshKey, setBreakdownRefreshKey] = useState(0);

  // Sheets & Drawers (`vaul`)
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [reconcileOpen, setReconcileOpen] = useState(false);
  const [telemetryOpen, setTelemetryOpen] = useState(false);
  const [detailTx, setDetailTx] = useState<TransactionItem | null>(null);
  const [parseErrorTx, setParseErrorTx] = useState<TransactionItem | null>(null);

  // Cross-tab jump question
  const [pendingAnalystQuestion, setPendingAnalystQuestion] = useState<string | null>(null);

  // Toast queue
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
    const savedTheme = window.localStorage.getItem(STORAGE_THEME_KEY);
    const isDark = savedTheme === "dark";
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
    const [stsRes, txRes, acctRes, obRes, catRes, hitlRes, alertRes, fxRes] =
      await Promise.all([
        getSafeToSpend(authToken),
        getTransactions(authToken, 200),
        getAccounts(authToken),
        getObligations(authToken).catch(() => [] as ObligationItem[]),
        getCategories(authToken),
        getPendingHitl(authToken),
        getAlerts(authToken),
        getFxRate(authToken, "JPY", "VND").catch(() => null),
      ]);

    setSafeToSpend(stsRes);
    setTransactions(txRes);
    setAccounts(acctRes);
    setObligations(obRes);
    setCategories(catRes);
    setPendingHitl(hitlRes);
    setAlerts(alertRes);
    setBreakdownRefreshKey((k) => k + 1);
    if (fxRes) {
      const r = toNumeric(fxRes.rate);
      if (r > 0) setJpyToVndRate(r);
    }
    return {
      txCount: txRes.filter((t) => t.status !== "merged_duplicate").length,
      hitlCount: hitlRes.length,
    };
  }, []);

  // Restore saved session if still valid
  useEffect(() => {
    const restore = async () => {
      try {
        const sessionToken = window.sessionStorage.getItem(STORAGE_TOKEN_KEY);
        const sessionMode = window.sessionStorage.getItem(STORAGE_MODE_KEY);
        const localToken = window.localStorage.getItem(STORAGE_TOKEN_KEY);
        const localMode = window.localStorage.getItem(STORAGE_MODE_KEY);

        const savedToken = sessionToken || localToken;
        const savedMode = sessionToken ? sessionMode : localMode;
        const fromSession = Boolean(sessionToken);

        if (!savedToken) {
          setBootstrapping(false);
          return;
        }
        const profile = await getMe(savedToken);
        setToken(savedToken);
        setMode(savedMode === "sandbox" ? "sandbox" : "user");
        setUser(profile);
        await refreshWorkspace(savedToken);
        if (!fromSession && savedMode === "sandbox") {
          window.localStorage.removeItem(STORAGE_TOKEN_KEY);
          window.localStorage.removeItem(STORAGE_MODE_KEY);
        }
      } catch {
        window.sessionStorage.removeItem(STORAGE_TOKEN_KEY);
        window.sessionStorage.removeItem(STORAGE_MODE_KEY);
        window.localStorage.removeItem(STORAGE_TOKEN_KEY);
        window.localStorage.removeItem(STORAGE_MODE_KEY);
      } finally {
        setBootstrapping(false);
      }
    };
    void restore();
  }, [refreshWorkspace]);

  const persistAuthSession = useCallback(
    (accessToken: string, authMode: "user" | "sandbox") => {
      if (authMode === "sandbox") {
        window.sessionStorage.setItem(STORAGE_TOKEN_KEY, accessToken);
        window.sessionStorage.setItem(STORAGE_MODE_KEY, "sandbox");
      } else {
        window.sessionStorage.removeItem(STORAGE_TOKEN_KEY);
        window.sessionStorage.removeItem(STORAGE_MODE_KEY);
        window.localStorage.setItem(STORAGE_TOKEN_KEY, accessToken);
        window.localStorage.setItem(STORAGE_MODE_KEY, "user");
      }
    },
    []
  );

  const handleAuthenticated = async (
    auth: AuthTokenResponse | SandboxStartResponse
  ) => {
    persistAuthSession(auth.access_token, auth.mode);
    setToken(auth.access_token);
    setMode(auth.mode);
    setUser(auth.user);
    setActiveTab("analyst");
    const counts = await refreshWorkspace(auth.access_token);
    if ("seeded" in auth) {
      pushToast(
        pick(
          `Demo Kỹ sư AI sẵn sàng · ${counts.txCount} giao dịch`,
          `AI Engineer Demo ready · ${counts.txCount} transactions`
        ),
        "safe"
      );
    }
  };

  const handleSignOut = () => {
    window.sessionStorage.removeItem(STORAGE_TOKEN_KEY);
    window.sessionStorage.removeItem(STORAGE_MODE_KEY);
    window.localStorage.removeItem(STORAGE_TOKEN_KEY);
    window.localStorage.removeItem(STORAGE_MODE_KEY);
    setToken(null);
    setUser(null);
    setSafeToSpend(null);
    setTransactions([]);
    setAccounts([]);
    setObligations([]);
    setPendingHitl([]);
    setAlerts([]);
    setSettingsOpen(false);
    setReconcileOpen(false);
    setTelemetryOpen(false);
    setDetailTx(null);
    setParseErrorTx(null);
  };

  const handleSwitchBaseCurrency = async () => {
    if (!token || !user || switchingCcy) return;
    const currentCcy = user.base_currency.toUpperCase();
    const nextCcy = currentCcy === "JPY" ? "VND" : "JPY";
    setSwitchingCcy(true);

    try {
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

      const currentIncome = toNumeric(
        String(user.settings_json?.monthly_income ?? "0")
      );
      let nextIncome: string | undefined;
      if (currentIncome > 0) {
        const convertedIncome =
          currentCcy === "JPY" && nextCcy === "VND"
            ? Math.round(currentIncome * jpyToVndRate)
            : currentCcy === "VND" && nextCcy === "JPY"
              ? Math.round(currentIncome / jpyToVndRate)
              : currentIncome;
        nextIncome = String(convertedIncome);
      }

      const updated = await updateMe(token, {
        base_currency: nextCcy,
        monthly_savings_target: nextTarget,
        monthly_income: nextIncome,
      });
      setUser(updated);
      await refreshWorkspace(token);
      pushToast(
        pick(`Đã chuyển sang đơn vị ${nextCcy}`, `Switched display to ${nextCcy}`),
        "neutral"
      );
    } catch (err) {
      pushToast(
        err instanceof Error
          ? err.message
          : pick("Không thể đổi đơn vị tiền", "Currency switch failed"),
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
      pick(
        `Đã cập nhật số dư · ${res.account_name}`,
        `Balance updated · ${res.account_name}`
      ),
      "safe"
    );
  };

  const handleTransactionUpdated = async (updated: TransactionItem) => {
    setTransactions((prev) =>
      prev.map((tx) => (tx.id === updated.id ? updated : tx))
    );
    setDetailTx(updated);
    setBreakdownRefreshKey((k) => k + 1);
    pushToast(pick("Đã cập nhật giao dịch", "Transaction updated"), "safe");
  };

  const handleParseErrorReported = () => {
    pushToast(
      pick("Đã gửi báo lỗi — cảm ơn bạn!", "Report sent — thank you!"),
      "safe"
    );
  };

  const handleHitlConfirmed = async (txId: string) => {
    setPendingHitl((prev) => prev.filter((item) => item.id !== txId));
    if (token) {
      await refreshWorkspace(token);
    }
    pushToast(
      pick(
        "Đã lưu · AnFlow sẽ tự nhớ lần sau",
        "Saved · AnFlow will remember next time"
      ),
      "safe"
    );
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

  const handleOnboardingCompleted = async (res: OnboardingResponse) => {
    const activeToken = res.access_token || token;
    if (res.access_token) {
      persistAuthSession(res.access_token, "user");
      setToken(res.access_token);
    }
    setUser(res.user);
    setAccounts(res.accounts);
    setSafeToSpend(res.safe_to_spend);
    setActiveTab("analyst");
    if (activeToken) {
      await refreshWorkspace(activeToken);
    }
    const imported = res.imported_transactions_count ?? 0;
    if (imported > 0) {
      pushToast(
        pick(
          `Thiết lập xong · Đã nhập ${imported} giao dịch lịch sử`,
          `Setup complete · Imported ${imported} past transactions`
        ),
        "safe"
      );
    } else {
      pushToast(
        pick(
          `Sẵn sàng theo dõi chi tiêu (${res.user.base_currency})`,
          `Safe-to-Spend ready (${res.user.base_currency})`
        ),
        "safe"
      );
    }
  };

  const handleSwitchExistingAccount = async (
    auth: AuthTokenResponse,
    importedCount: number
  ) => {
    persistAuthSession(auth.access_token, "user");
    setToken(auth.access_token);
    setMode("user");
    setUser(auth.user);
    setActiveTab("analyst");
    await refreshWorkspace(auth.access_token);
    pushToast(
      importedCount > 0
        ? pick(
            `Chào mừng trở lại · Đã nhập thêm +${importedCount} giao dịch`,
            `Welcome back · Imported +${importedCount} transactions`
          )
        : pick("Chào mừng bạn trở lại AnFlow!", "Welcome back to AnFlow!"),
      "safe"
    );
  };

  const handleEmailClaimed = (auth: AuthTokenResponse) => {
    persistAuthSession(auth.access_token, "user");
    setToken(auth.access_token);
    setUser(auth.user);
  };

  const handleAccountCreated = async (acct: AccountItem) => {
    if (!token) return;
    await refreshWorkspace(token);
    pushToast(
      pick(`Đã thêm ví · ${acct.name}`, `Wallet added · ${acct.name}`),
      "safe"
    );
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
  // Full-screen onboarding gate: hides bottom nav until completed
  const needsOnboarding =
    !isSandbox && user.settings_json?.onboarding_completed !== true;

  if (needsOnboarding) {
    return (
      <>
        <AdaptiveOnboardingAgent
          token={token}
          user={user}
          darkMode={darkMode}
          onToggleTheme={toggleTheme}
          onSignOut={handleSignOut}
          onCompleted={(res) => void handleOnboardingCompleted(res)}
          onSwitchExistingAccount={(auth, imported) =>
            void handleSwitchExistingAccount(auth, imported)
          }
          onToast={pushToast}
        />
        <MonoToastStack toasts={toasts} onDismiss={dismissToast} />
      </>
    );
  }

  return (
    <div className="min-h-dvh bg-[var(--bg-canvas)] text-[var(--fg-primary)]">
      {/* ULTRA-MINIMAL TOP HEADER: Only ANFLOW (left) + ⚙︎ Settings (right), + AI TELEMETRY strictly in Sandbox */}
      <header className="sticky top-0 z-30 border-b border-[var(--border-hairline)] bg-[var(--bg-canvas)]/95 backdrop-blur-sm">
        <div className="mx-auto flex h-14 w-full max-w-md items-center justify-between gap-2 px-4 sm:max-w-2xl">
          <div className="flex min-w-0 items-center gap-2">
            <span className="font-mono text-xs font-semibold tracking-[0.18em] text-[var(--fg-primary)] sm:text-sm">
              ANFLOW
            </span>
            {isSandbox && (
              <span
                data-testid="sandbox-demo-badge"
                className="inline-flex items-center gap-1 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-2 py-0.5 font-mono text-[9px] uppercase tracking-[0.12em] text-[var(--fg-secondary)]"
              >
                <span className="h-1.5 w-1.5 rounded-full bg-[var(--accent-safe)]" />
                DEMO
              </span>
            )}
          </div>

          <div className="flex shrink-0 items-center gap-1.5">
            {isSandbox && (
              <button
                type="button"
                onClick={() => setTelemetryOpen(true)}
                data-testid="ai-telemetry-pill"
                aria-label="Open AI Engineering Telemetry"
                className="inline-flex min-h-[44px] items-center gap-1.5 rounded-full border border-[var(--border-strong)] bg-[var(--bg-surface)] px-3 font-mono text-[10px] font-semibold uppercase tracking-[0.1em] text-[var(--fg-primary)] transition-colors hover:border-[var(--fg-primary)]"
              >
                <span className="h-2 w-2 shrink-0 rounded-full bg-[var(--accent-signal)] animate-signal-dot" />
                <span>AI TELEMETRY</span>
              </button>
            )}

            <button
              type="button"
              onClick={() => setSettingsOpen(true)}
              data-testid="open-settings-btn"
              aria-label={pick("Mở cài đặt", "Open settings")}
              title={pick("Cài đặt", "Settings")}
              className="flex min-h-[44px] min-w-[44px] items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-secondary)] transition-colors hover:border-[var(--border-strong)] hover:text-[var(--fg-primary)]"
            >
              <Settings className="h-4 w-4" />
            </button>
          </div>
        </div>
      </header>

      {/* MAIN CONTENT SHELL */}
      <main className="mx-auto w-full max-w-md px-4 pt-4 pb-[calc(env(safe-area-inset-bottom)+7.5rem)] sm:max-w-2xl">
        {activeTab === "analyst" && (
          <AnalystScreen
            token={token}
            user={user}
            isSandbox={isSandbox}
            baseCurrency={baseCurrency}
            jpyToVndRate={jpyToVndRate}
            safeToSpend={safeToSpend}
            categories={categories}
            pendingHitl={pendingHitl}
            pendingQuestion={pendingAnalystQuestion}
            onPendingQuestionConsumed={() => setPendingAnalystQuestion(null)}
            onJumpToFlow={() => setActiveTab("flow")}
            onHitlConfirmed={(txId) => handleHitlConfirmed(txId)}
            onWorkspaceMutated={async () => {
              const [profile] = await Promise.all([
                getMe(token),
                refreshWorkspace(token),
              ]);
              setUser(profile);
            }}
            onToast={pushToast}
          />
        )}

        {activeTab === "flow" && (
          <FlowScreen
            token={token}
            user={user}
            darkMode={darkMode}
            safeToSpend={safeToSpend}
            transactions={transactions}
            categories={categories}
            alerts={alerts}
            baseCurrency={baseCurrency}
            jpyToVndRate={jpyToVndRate}
            breakdownRefreshKey={breakdownRefreshKey}
            onSelectTransaction={(tx) => setDetailTx(tx)}
            onDismissAlert={(id) => void handleDismissAlert(id)}
            onJumpToAnalyst={handleJumpToAnalyst}
          />
        )}
      </main>

      {/* TOASTS */}
      <MonoToastStack toasts={toasts} onDismiss={dismissToast} />

      {/* STRICT 2-TAB AI-FIRST BOTTOM NAVIGATION */}
      <nav
        aria-label={pick("Điều hướng chính", "Primary Navigation")}
        data-testid="bottom-nav"
        className="fixed inset-x-0 bottom-0 z-30 border-t border-[var(--border-hairline)] bg-[var(--bg-surface)]/95 backdrop-blur-sm pb-[env(safe-area-inset-bottom)]"
      >
        <div className="mx-auto grid h-16 w-full max-w-md grid-cols-2 px-4 sm:max-w-2xl">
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
            <div className="relative">
              <Sparkles className="h-5 w-5" />
              {pendingHitl.length > 0 && (
                <span
                  data-testid="nav-hitl-badge"
                  className="money-num absolute -top-1.5 -right-3 flex h-4 min-w-[16px] items-center justify-center rounded-full bg-[var(--accent-warn)] px-1 text-[9px] font-bold text-white"
                >
                  {pendingHitl.length}
                </span>
              )}
            </div>
            <span className="text-[11px] font-medium leading-none">
              {pick("Trợ lí AI", "AI Copilot")}
            </span>
          </button>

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
            <span className="text-[11px] font-medium leading-none">
              {pick("Dòng tiền", "Flow")}
            </span>
          </button>
        </div>
      </nav>

      {/* UNIFIED SETTINGS DRAWER */}
      <SettingsDrawer
        open={settingsOpen}
        onOpenChange={setSettingsOpen}
        token={token}
        user={user}
        isSandbox={isSandbox}
        accounts={accounts}
        obligations={obligations}
        baseCurrency={baseCurrency}
        jpyToVndRate={jpyToVndRate}
        darkMode={darkMode}
        switchingCcy={switchingCcy}
        onToggleTheme={toggleTheme}
        onSwitchBaseCurrency={handleSwitchBaseCurrency}
        onOpenReconcile={() => setReconcileOpen(true)}
        onUserUpdated={(updated) => setUser(updated)}
        onEmailClaimed={handleEmailClaimed}
        onWorkspaceMutated={async () => {
          const [profile] = await Promise.all([
            getMe(token),
            refreshWorkspace(token),
          ]);
          setUser(profile);
        }}
        onSignOut={handleSignOut}
        onToast={pushToast}
      />

      {/* GUILT-FREE RECONCILIATION SHEET */}
      <ReconcileSheet
        open={reconcileOpen}
        onOpenChange={setReconcileOpen}
        token={token}
        baseCurrency={baseCurrency}
        accounts={accounts}
        onReconciled={(res) => void handleReconciled(res)}
        onAccountCreated={(acct) => void handleAccountCreated(acct)}
      />

      {/* TRANSACTION DETAIL SHEET (Parse Error hidden unless isSandbox) */}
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
        userTimezone={user.timezone}
        showTelemetry={isSandbox}
        onUpdated={(tx) => void handleTransactionUpdated(tx)}
        onConfirmed={(txId) => handleHitlConfirmed(txId)}
        onOpenParseError={(tx) => {
          if (isSandbox) setParseErrorTx(tx);
        }}
      />

      {/* PORTFOLIO SHOWCASE LAYER — STRICTLY SANDBOX ONLY */}
      {isSandbox && (
        <>
          <ParseErrorReportSheet
            open={parseErrorTx !== null}
            onOpenChange={(open) => {
              if (!open) setParseErrorTx(null);
            }}
            token={token}
            transaction={parseErrorTx}
            onReported={handleParseErrorReported}
          />

          <AiTelemetryDrawer
            open={telemetryOpen}
            onOpenChange={setTelemetryOpen}
            token={token}
            onSimulationCompleted={() => {
              if (token) void refreshWorkspace(token);
            }}
          />
        </>
      )}
    </div>
  );
}
