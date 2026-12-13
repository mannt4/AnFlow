"use client";

import React, { useState } from "react";
import { ArrowRight, Moon, Shield, Sun, Terminal } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Badge } from "@/components/ui/badge";
import { loginDevUser, startSandbox } from "@/lib/api";
import type { AuthTokenResponse, SandboxStartResponse } from "@/lib/types";

interface LandingEntryProps {
  darkMode: boolean;
  onToggleTheme: () => void;
  onAuthenticated: (auth: AuthTokenResponse | SandboxStartResponse) => void;
}

export function LandingEntry({
  darkMode,
  onToggleTheme,
  onAuthenticated,
}: LandingEntryProps) {
  const [launchingDemo, setLaunchingDemo] = useState(false);
  const [showSignIn, setShowSignIn] = useState(false);
  const [email, setEmail] = useState("minh.tokyo@anflow.local");
  const [baseCurrency, setBaseCurrency] = useState<"JPY" | "VND">("JPY");
  const [signingIn, setSigningIn] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleLaunchDemo = async () => {
    setLaunchingDemo(true);
    setError(null);
    try {
      const res = await startSandbox();
      onAuthenticated(res);
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "Could not reach AnFlow backend. Check if API is running on port 8000."
      );
    } finally {
      setLaunchingDemo(false);
    }
  };

  const handleSignIn = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!email.trim()) return;
    setSigningIn(true);
    setError(null);
    try {
      const res = await loginDevUser({
        email: email.trim(),
        display_name: email.split("@")[0] || "AnFlow User",
        base_currency: baseCurrency,
        timezone: baseCurrency === "VND" ? "Asia/Ho_Chi_Minh" : "Asia/Tokyo",
      });
      onAuthenticated(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Sign-in failed");
    } finally {
      setSigningIn(false);
    }
  };

  return (
    <div className="flex min-h-dvh flex-col bg-[var(--bg-canvas)] text-[var(--fg-primary)]">
      {/* Minimal Top Bar */}
      <header className="mx-auto flex h-14 w-full max-w-md items-center justify-between px-4 sm:max-w-xl">
        <div className="flex items-center gap-2">
          <span className="h-2 w-2 rounded-full bg-[var(--accent-safe)]" />
          <span className="font-mono text-sm font-semibold tracking-[0.2em]">
            ANFLOW
          </span>
        </div>
        <button
          type="button"
          onClick={onToggleTheme}
          aria-label="Toggle color theme"
          className="flex min-h-[44px] min-w-[44px] items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-secondary)] hover:border-[var(--border-strong)] hover:text-[var(--fg-primary)]"
        >
          {darkMode ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
        </button>
      </header>

      <main className="mx-auto flex w-full max-w-md flex-1 flex-col justify-center px-4 py-8 sm:max-w-xl">
        {/* Hero Card with restrained Nothing Dot-Matrix backdrop */}
        <div className="relative overflow-hidden rounded-[20px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-6 sm:p-8">
          <div
            aria-hidden="true"
            className="pointer-events-none absolute inset-0 bg-dot-matrix opacity-[0.06] dark:opacity-[0.09]"
          />

          <div className="relative z-10 space-y-6">
            <div className="space-y-3">
              <div className="flex flex-wrap items-center gap-2">
                <Badge variant="outline">AN / 安心 · TOKYO ↔ SAIGON</Badge>
                <Badge variant="safe">PRIVACY-FIRST PWA</Badge>
              </div>
              <h1 className="text-3xl font-semibold tracking-tight text-[var(--fg-primary)] sm:text-4xl">
                Zero-touch multi-currency clarity.
              </h1>
              <p className="text-sm leading-relaxed text-[var(--fg-secondary)]">
                Built for real cross-border life in{" "}
                <span className="font-mono text-[var(--fg-primary)]">JPY</span>{" "}
                and{" "}
                <span className="font-mono text-[var(--fg-primary)]">VND</span>.
                Guilt-free Safe-to-Spend, batch history screenshots, 3-second
                VN/JP/EN voice capture, and an RLS-verified AI Financial Analyst.
              </p>
            </div>

            {/* Primary 1-Click Recruiter Sandbox Action */}
            <div className="space-y-2.5">
              <Button
                type="button"
                size="lg"
                onClick={handleLaunchDemo}
                disabled={launchingDemo}
                data-testid="launch-live-demo-btn"
                className="w-full justify-between px-5 font-mono text-xs uppercase tracking-[0.12em]"
              >
                <span className="inline-flex items-center gap-2.5">
                  <span className="h-2 w-2 rounded-full bg-[var(--accent-signal)] animate-signal-dot" />
                  {launchingDemo
                    ? "SEEDING 90 DAYS JPY + VND..."
                    : "LAUNCH LIVE DEMO (NO SIGN-IN)"}
                </span>
                <ArrowRight className="h-4 w-4" />
              </Button>
              <p className="text-center font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--fg-muted)]">
                ISOLATED SANDBOX · 90D TOKYO + SAIGON LEDGER · LIVE AI TELEMETRY
              </p>
            </div>

            {/* Secondary Sign-In Path */}
            <div className="border-t border-[var(--border-hairline)] pt-4">
              {!showSignIn ? (
                <Button
                  type="button"
                  variant="outline"
                  onClick={() => setShowSignIn(true)}
                  data-testid="open-email-signin-btn"
                  className="w-full font-mono text-xs uppercase tracking-[0.12em]"
                >
                  Sign In with Email
                </Button>
              ) : (
                <form onSubmit={handleSignIn} className="space-y-3">
                  <div className="flex items-center justify-between">
                    <span className="micro-label">SIGN IN (DEV JWT SESSION)</span>
                    <button
                      type="button"
                      onClick={() => setShowSignIn(false)}
                      className="font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--fg-muted)] hover:text-[var(--fg-primary)]"
                    >
                      CLOSE
                    </button>
                  </div>
                  <Input
                    type="email"
                    required
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    data-testid="signin-email-input"
                    placeholder="you@example.com"
                  />
                  <div className="flex items-center gap-2">
                    {(["JPY", "VND"] as const).map((ccy) => (
                      <button
                        key={ccy}
                        type="button"
                        onClick={() => setBaseCurrency(ccy)}
                        className={`min-h-[44px] flex-1 rounded-[12px] border font-mono text-xs uppercase tracking-[0.12em] transition-colors ${
                          baseCurrency === ccy
                            ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                            : "border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-secondary)]"
                        }`}
                      >
                        BASE: {ccy}
                      </button>
                    ))}
                  </div>
                  <Button
                    type="submit"
                    variant="outline"
                    disabled={signingIn}
                    data-testid="signin-submit-btn"
                    className="w-full font-mono text-xs uppercase tracking-[0.12em]"
                  >
                    {signingIn ? "AUTHENTICATING..." : "CONTINUE"}
                  </Button>
                </form>
              )}
            </div>

            {error && (
              <p className="rounded-[12px] border border-[var(--accent-warn)]/40 bg-[var(--accent-warn-soft)] px-3.5 py-2.5 font-mono text-xs text-[var(--accent-warn)]">
                {error}
              </p>
            )}
          </div>
        </div>

        {/* Architectural Spec Strip (Swiss hairline table, zero fluff) */}
        <div className="mt-5 overflow-hidden rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] divide-y divide-[var(--border-hairline)]">
          <div className="flex items-center justify-between gap-3 px-4 py-3">
            <span className="inline-flex items-center gap-2 font-mono text-[11px] uppercase tracking-[0.12em] text-[var(--fg-secondary)]">
              <Shield className="h-3.5 w-3.5 text-[var(--accent-safe)]" />
              TIER 0 PRIVACY GATE
            </span>
            <span className="font-mono text-[11px] text-[var(--fg-muted)]">
              LOCAL PII SCRUB · ZERO RAW EMAILS
            </span>
          </div>
          <div className="flex items-center justify-between gap-3 px-4 py-3">
            <span className="inline-flex items-center gap-2 font-mono text-[11px] uppercase tracking-[0.12em] text-[var(--fg-secondary)]">
              <Terminal className="h-3.5 w-3.5 text-[var(--fg-primary)]" />
              SELF-HEALING ENGINE
            </span>
            <span className="font-mono text-[11px] text-[var(--fg-muted)]">
              $0 TEMPLATE HITS · &lt;20MS P95
            </span>
          </div>
          <div className="flex items-center justify-between gap-3 px-4 py-3">
            <span className="inline-flex items-center gap-2 font-mono text-[11px] uppercase tracking-[0.12em] text-[var(--fg-secondary)]">
              <span className="h-2 w-2 rounded-full bg-[var(--accent-safe)]" />
              DETERMINISTIC AGENT
            </span>
            <span className="font-mono text-[11px] text-[var(--fg-muted)]">
              SQLGLOT AST + POSTGRES RLS
            </span>
          </div>
        </div>
      </main>
    </div>
  );
}
