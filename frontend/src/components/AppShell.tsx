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
import { useI18n } from "@/lib/i18n";
import type {
  AccountItem,
  AuthTokenResponse,
  CategoryItem,
  IngestResult,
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

type TabKey = "flow" | "capture" | "analyst";

const STORAGE_TOKEN_KEY = "anflow_token_v3";
const STORAGE_MODE_KEY = "anflow_mode_v3";
const STORAGE_THEME_KEY = "anflow_theme_v3";
const STORAGE_ENGINEER_KEY = "anflow_engineer_mode_v1";

export function AppShell() {
  const { lang, toggleLang, pick } = useI18n();
  const [darkMode, setDarkMode] = useState(false);
  const [engineerMode, setEngineerMode] = useState(false);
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
  const [quickCaptureFocus, setQuickCaptureFocus] = useState<"screenshot" | "text">("screenshot");
  const [voiceOpen, setVoiceOpen] = useState(false);
  const [telemetryOpen, setTelemetryOpen] = useState(false);
  const [detailTx, setDetailTx] = useState<TransactionItem | null>(null);
  const [parseErrorTx, setParseErrorTx] = useState<TransactionItem | null>(null);

  // Cross-tab Analyst jump question & Auto-Forward deep link
  const [pendingAnalystQuestion, setPendingAnalystQuestion] = useState<string | null>(
    null
  );
  const [autoExpandAutoForward, setAutoExpandAutoForward] = useState(false);

  // Track post-onboarding capture completion for unified 3-step checklist
  const [hasPostOnboardingCapture, setHasPostOnboardingCapture] = useState(false);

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

  // Theme & Engineer Mode initialization
  useEffect(() => {
    const savedTheme = window.localStorage.getItem(STORAGE_THEME_KEY);
    const isDark = savedTheme === "dark";
    setDarkMode(isDark);
    document.documentElement.classList.toggle("dark", isDark);

    const savedEng = window.localStorage.getItem(STORAGE_ENGINEER_KEY);
    setEngineerMode(savedEng === "1");
  }, []);

  const toggleTheme = useCallback(() => {
    setDarkMode((prev) => {
      const next = !prev;
      document.documentElement.classList.toggle("dark", next);
      window.localStorage.setItem(STORAGE_THEME_KEY, next ? "dark" : "light");
      return next;
    });
  }, []);

  const toggleEngineerMode = useCallback(() => {
    setEngineerMode((prev) => {
      const next = !prev;
      window.localStorage.setItem(STORAGE_ENGINEER_KEY, next ? "1" : "0");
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
    return { txCount: txRes.filter((t) => t.status !== "merged_duplicate").length, hitlCount: hitlRes.length };
  }, []);

  // Restore saved session if still valid:
  // - Sandbox sessions live ephemerally in sessionStorage
  // - Real & guest PWA sessions persist in localStorage so reopening lands straight on Flow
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
        setHasPostOnboardingCapture(
          window.localStorage.getItem(`anflow_post_onboarding_capture_${profile.id}`) === "1"
        );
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

  const persistAuthSession = useCallback((accessToken: string, authMode: "user" | "sandbox") => {
    if (authMode === "sandbox") {
      window.sessionStorage.setItem(STORAGE_TOKEN_KEY, accessToken);
      window.sessionStorage.setItem(STORAGE_MODE_KEY, "sandbox");
    } else {
      window.sessionStorage.removeItem(STORAGE_TOKEN_KEY);
      window.sessionStorage.removeItem(STORAGE_MODE_KEY);
      window.localStorage.setItem(STORAGE_TOKEN_KEY, accessToken);
      window.localStorage.setItem(STORAGE_MODE_KEY, "user");
    }
  }, []);

  const handleAuthenticated = async (
    auth: AuthTokenResponse | SandboxStartResponse
  ) => {
    persistAuthSession(auth.access_token, auth.mode);
    setToken(auth.access_token);
    setMode(auth.mode);
    setUser(auth.user);
    setHasPostOnboardingCapture(
      window.localStorage.getItem(`anflow_post_onboarding_capture_${auth.user.id}`) === "1"
    );
    setActiveTab("flow");
    const counts = await refreshWorkspace(auth.access_token);
    if ("seeded" in auth) {
      pushToast(
        pick(
          `Bản Demo sẵn sàng · ${counts.txCount} giao dịch · ${counts.hitlCount} cần xác nhận`,
          `Demo ready · ${counts.txCount} transactions · ${counts.hitlCount} to confirm`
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
    setPendingHitl([]);
    setAlerts([]);
    setHasPostOnboardingCapture(false);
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
      const sts = await getSafeToSpend(token);
      setSafeToSpend(sts);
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
    pushToast(pick("Đã cập nhật giao dịch", "Transaction updated"), "safe");
  };

  const handleParseErrorReported = () => {
    pushToast(
      pick("Đã gửi báo lỗi — cảm ơn bạn!", "Report sent — thank you!"),
      "safe"
    );
  };

  const handleIngestSuccess = async (res: IngestResult, label: string) => {
    if (!token) return;
    if (user && res.transactions_created > 0) {
      window.localStorage.setItem(`anflow_post_onboarding_capture_${user.id}`, "1");
      setHasPostOnboardingCapture(true);
    }
    await refreshWorkspace(token);
    pushToast(
      pick(
        `${label} · Đã ghi +${res.transactions_created} giao dịch`,
        `${label} · Added +${res.transactions_created} transaction${res.transactions_created !== 1 ? "s" : ""}`
      ),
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

  const handleOpenAutoForward = () => {
    setAutoExpandAutoForward(true);
    setActiveTab("analyst");
  };

  const handleOpenQuickCapture = (focus: "screenshot" | "text" = "screenshot") => {
    setQuickCaptureFocus(focus);
    setQuickCaptureOpen(true);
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
    setHasPostOnboardingCapture(
      window.localStorage.getItem(`anflow_post_onboarding_capture_${auth.user.id}`) === "1"
    );
    setActiveTab("flow");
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
  const showTelemetry = isSandbox || engineerMode;

  return (
    <div className="min-h-dvh bg-[var(--bg-canvas)] text-[var(--fg-primary)]">
      {/* TOP MINIMAL HEADER (Nothing OS Swiss Hairline — zero floating overlaps on 390px) */}
      <header className="sticky top-0 z-30 border-b border-[var(--border-hairline)] bg-[var(--bg-canvas)]/95 backdrop-blur-sm">
        <div className="mx-auto flex h-14 w-full max-w-md items-center justify-between gap-1.5 px-3 sm:max-w-2xl sm:px-4">
          <div className="flex min-w-0 items-center gap-1.5">
            <span className="font-mono text-xs font-semibold tracking-[0.16em] text-[var(--fg-primary)] sm:text-sm">
              ANFLOW
            </span>
            {isSandbox && (
              <span className="hidden items-center gap-1 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-2 py-0.5 font-mono text-[9px] uppercase tracking-[0.12em] text-[var(--fg-secondary)] sm:inline-flex">
                <span className="h-1.5 w-1.5 rounded-full bg-[var(--accent-safe)]" />
                DEMO
              </span>
            )}
          </div>

          <div className="flex shrink-0 items-center gap-1 sm:gap-1.5">
            {/* Compact VI / EN Toggle Pill */}
            <button
              type="button"
              onClick={toggleLang}
              data-testid="lang-toggle-btn"
              aria-label={pick("Đổi ngôn ngữ sang Tiếng Anh", "Switch language to Vietnamese")}
              className="flex min-h-[44px] items-center gap-0.5 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-2.5 font-mono text-[10px] font-medium tracking-[0.06em] transition-colors hover:border-[var(--border-strong)] sm:px-3 sm:text-[11px]"
            >
              <span
                className={
                  lang === "vi"
                    ? "font-semibold text-[var(--fg-primary)]"
                    : "text-[var(--fg-muted)]"
                }
              >
                VI
              </span>
              <span className="text-[var(--border-strong)]">/</span>
              <span
                className={
                  lang === "en"
                    ? "font-semibold text-[var(--fg-primary)]"
                    : "text-[var(--fg-muted)]"
                }
              >
                EN
              </span>
            </button>

            {/* Base Currency Toggle Pill: JPY / VND */}
            <button
              type="button"
              onClick={() => void handleSwitchBaseCurrency()}
              disabled={switchingCcy}
              data-testid="currency-toggle-btn"
              aria-label={pick(
                "Đổi đơn vị tiền giữa JPY và VND",
                "Switch base currency between JPY and VND"
              )}
              className="flex min-h-[44px] items-center gap-0.5 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-2.5 font-mono text-[10px] font-medium tracking-[0.06em] transition-colors hover:border-[var(--border-strong)] sm:px-3 sm:text-[11px]"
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

            {/* Relocated AI Telemetry Header Pill — ONLY visible in Sandbox or Engineer Mode */}
            {showTelemetry && (
              <button
                type="button"
                onClick={() => setTelemetryOpen(true)}
                data-testid="ai-telemetry-pill"
                aria-label="Open AI Engineering Telemetry"
                className="inline-flex min-h-[44px] items-center gap-1.5 rounded-full border border-[var(--border-strong)] bg-[var(--bg-surface)] px-2.5 font-mono text-[10px] font-semibold uppercase tracking-[0.1em] text-[var(--fg-primary)] transition-colors hover:border-[var(--fg-primary)] sm:px-3"
              >
                <span className="h-2 w-2 shrink-0 rounded-full bg-[var(--accent-signal)] animate-signal-dot" />
                <span className="sm:hidden">AI</span>
                <span className="hidden sm:inline">TELEMETRY</span>
              </button>
            )}

            {/* Dark / Light Mode Toggle */}
            <button
              type="button"
              onClick={toggleTheme}
              data-testid="theme-toggle-btn"
              aria-label={pick("Đổi giao diện Sáng / Tối", "Toggle dark mode")}
              className="flex min-h-[44px] min-w-[44px] items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-secondary)] hover:border-[var(--border-strong)] hover:text-[var(--fg-primary)]"
            >
              {darkMode ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
            </button>

            {/* Sign Out / Exit Session */}
            <button
              type="button"
              onClick={handleSignOut}
              aria-label={pick("Đăng xuất", "Exit session")}
              title={pick("Đăng xuất", "Exit session")}
              className="flex min-h-[44px] min-w-[44px] items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-secondary)] hover:border-[var(--border-strong)] hover:text-[var(--fg-primary)]"
            >
              <LogOut className="h-4 w-4" />
            </button>
          </div>
        </div>
      </header>

      {/* MAIN CONTENT SHELL (Generous bottom scroll clearance above frosted bottom nav) */}
      <main className="mx-auto w-full max-w-md px-4 pt-5 pb-[calc(env(safe-area-inset-bottom)+6.5rem)] sm:max-w-2xl">
        {activeTab === "flow" && (
          <FlowScreen
            token={token}
            user={user}
            isSandbox={isSandbox}
            safeToSpend={safeToSpend}
            transactions={transactions}
            accounts={accounts}
            categories={categories}
            alerts={alerts}
            baseCurrency={baseCurrency}
            jpyToVndRate={jpyToVndRate}
            hasPostOnboardingCapture={hasPostOnboardingCapture}
            onOnboardingCompleted={(res) => void handleOnboardingCompleted(res)}
            onSwitchExistingAccount={(auth, imported) =>
              void handleSwitchExistingAccount(auth, imported)
            }
            onOpenReconcile={() => setReconcileOpen(true)}
            onOpenQuickCapture={handleOpenQuickCapture}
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
            userTimezone={user.timezone}
            baseCurrency={baseCurrency}
            jpyToVndRate={jpyToVndRate}
            pendingHitl={pendingHitl}
            categories={categories}
            onOpenVoiceSheet={() => setVoiceOpen(true)}
            onIngestSuccess={(res, label) => void handleIngestSuccess(res, label)}
            onHitlConfirmed={(txId) => void handleHitlConfirmed(txId)}
            onToast={pushToast}
          />
        )}

        {activeTab === "analyst" && (
          <AnalystScreen
            token={token}
            user={user}
            isSandbox={isSandbox}
            engineerMode={engineerMode}
            onToggleEngineerMode={toggleEngineerMode}
            baseCurrency={baseCurrency}
            categories={categories}
            pendingQuestion={pendingAnalystQuestion}
            onPendingQuestionConsumed={() => setPendingAnalystQuestion(null)}
            autoExpandAutoForward={autoExpandAutoForward}
            onAutoForwardConsumed={() => setAutoExpandAutoForward(false)}
            onUserUpdated={(updated) => setUser(updated)}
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
      </main>

      {/* TOASTS (Safely floating above bottom nav — zero header/card overlap) */}
      <MonoToastStack toasts={toasts} onDismiss={dismissToast} />

      {/* FIXED 3-TAB BOTTOM NAVIGATION (Strictly 3 Core Screens) */}
      <nav
        aria-label={pick("Điều hướng chính", "Primary Navigation")}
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
            <span className="text-[11px] font-medium leading-none">
              {pick("Dòng tiền", "Flow")}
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
            <span className="text-[11px] font-medium leading-none">
              {pick("Ghi nhanh", "Capture")}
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
            <span className="text-[11px] font-medium leading-none">
              {pick("Trợ lý AI", "Analyst")}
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
        initialFocus={quickCaptureFocus}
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
        userTimezone={user.timezone}
        showTelemetry={showTelemetry}
        onUpdated={(tx) => void handleTransactionUpdated(tx)}
        onConfirmed={(txId) => handleHitlConfirmed(txId)}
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
        onCaptured={(res) =>
          void handleIngestSuccess(res, pick("Giọng nói", "Voice capture"))
        }
      />

      {showTelemetry && (
        <AiTelemetryDrawer
          open={telemetryOpen}
          onOpenChange={setTelemetryOpen}
          token={token}
          onSimulationCompleted={() => {
            if (token) void refreshWorkspace(token);
          }}
        />
      )}
    </div>
  );
}
