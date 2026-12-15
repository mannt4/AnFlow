"use client";

import React, { useState } from "react";
import { ArrowLeftRight, ArrowRight, Moon, Scale, Shield, Sun, Terminal } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Badge } from "@/components/ui/badge";
import { loginDevUser, startGuestSession, startSandbox } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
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
  const { lang, toggleLang, pick } = useI18n();
  const [launchingDemo, setLaunchingDemo] = useState(false);
  const [startingGuest, setStartingGuest] = useState(false);
  const [showSignIn, setShowSignIn] = useState(false);
  const [email, setEmail] = useState("");
  const [signingIn, setSigningIn] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleStartGuest = async () => {
    setStartingGuest(true);
    setError(null);
    try {
      const res = await startGuestSession();
      onAuthenticated(res);
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : pick(
              "Không thể khởi tạo phiên lúc này. Vui lòng thử lại.",
              "Could not start right now. Please try again."
            )
      );
    } finally {
      setStartingGuest(false);
    }
  };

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
          : pick(
              "Không thể kết nối tới máy chủ AnFlow. Vui lòng thử lại.",
              "Could not reach AnFlow backend. Please try again."
            )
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
        base_currency: "JPY",
        timezone: "Asia/Tokyo",
      });
      onAuthenticated(res);
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : pick("Đăng nhập thất bại. Vui lòng thử lại.", "Sign-in failed. Please try again.")
      );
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
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={toggleLang}
            data-testid="lang-toggle-btn"
            aria-label={pick("Đổi ngôn ngữ sang Tiếng Anh", "Switch language to Vietnamese")}
            className="flex min-h-[44px] items-center gap-1 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3 font-mono text-[11px] font-medium tracking-[0.1em] transition-colors hover:border-[var(--border-strong)]"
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

          <button
            type="button"
            onClick={onToggleTheme}
            data-testid="theme-toggle-btn"
            aria-label={pick("Đổi giao diện Sáng / Tối", "Toggle light and dark theme")}
            className="flex min-h-[44px] min-w-[44px] items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-secondary)] hover:border-[var(--border-strong)] hover:text-[var(--fg-primary)]"
          >
            {darkMode ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
          </button>
        </div>
      </header>

      <main className="mx-auto flex w-full max-w-md flex-1 flex-col justify-center px-4 py-6 sm:max-w-xl">
        {/* Hero Card */}
        <div className="relative overflow-hidden rounded-[20px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-6 sm:p-8">
          <div
            aria-hidden="true"
            className="pointer-events-none absolute inset-0 bg-dot-matrix opacity-[0.06] dark:opacity-[0.09]"
          />

          <div className="relative z-10 space-y-6">
            <div className="space-y-3">
              <div className="flex flex-wrap items-center gap-2">
                <Badge variant="outline">
                  {pick("AN / 安心 · NHẬT – VIỆT", "AN / 安心 · JAPAN – VIETNAM")}
                </Badge>
                <Badge variant="safe">
                  {pick("TIỀN YÊN (¥) & VND (₫)", "JPY (¥) & VND (₫)")}
                </Badge>
              </div>
              <h1 className="text-[28px] font-semibold leading-tight tracking-tight text-[var(--fg-primary)] sm:text-4xl">
                {pick(
                  "Trợ lý tài chính Nhật – Việt nhẹ nhàng, không áp lực.",
                  "Calm Japan–Vietnam AI finance, without the stress."
                )}
              </h1>
              <p className="text-sm leading-relaxed text-[var(--fg-secondary)]">
                {pick(
                  "Nhắn, nói giọng nói, gửi ảnh hóa đơn hoặc thả sao kê CSV/PDF ngay trong 1 khung chat duy nhất. Biết ngay hôm nay bạn có thể tiêu bao nhiêu bằng cả Yên (¥) và VND (₫).",
                  "Chat, speak, drop a receipt photo, or attach CSV/PDF statements in one unified copilot. Always know what's safe to spend today across JPY (¥) and VND (₫)."
                )}
              </p>
            </div>

            {/* Clean Primary CTAs: Get Started + Sign In */}
            <div className="space-y-2.5">
              <Button
                type="button"
                size="lg"
                disabled={startingGuest || launchingDemo}
                onClick={() => void handleStartGuest()}
                data-testid="start-guest-onboarding-btn"
                className="w-full min-h-[48px] justify-between px-5 text-sm font-semibold"
              >
                <span>
                  {startingGuest
                    ? pick("Đang chuẩn bị...", "Starting...")
                    : pick("Bắt đầu ngay", "Get Started")}
                </span>
                <ArrowRight className="h-4 w-4" />
              </Button>

              {!showSignIn ? (
                <Button
                  type="button"
                  variant="outline"
                  size="lg"
                  disabled={startingGuest || launchingDemo}
                  onClick={() => setShowSignIn(true)}
                  data-testid="open-email-signin-btn"
                  className="w-full min-h-[48px] text-sm font-medium"
                >
                  {pick("Đăng nhập", "Sign in")}
                </Button>
              ) : (
                <form
                  onSubmit={handleSignIn}
                  className="space-y-3 rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-4"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-semibold text-[var(--fg-primary)]">
                      {pick("Đăng nhập tài khoản đã có", "Sign in to your account")}
                    </span>
                    <button
                      type="button"
                      onClick={() => setShowSignIn(false)}
                      className="min-h-[44px] px-2 text-xs font-medium text-[var(--fg-muted)] hover:text-[var(--fg-primary)]"
                    >
                      {pick("Đóng", "Close")}
                    </button>
                  </div>
                  <Input
                    type="email"
                    required
                    autoFocus
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    data-testid="signin-email-input"
                    placeholder={pick("ban@example.com", "you@example.com")}
                  />
                  <Button
                    type="submit"
                    size="lg"
                    disabled={signingIn || !email.trim()}
                    data-testid="signin-submit-btn"
                    className="w-full min-h-[44px] text-sm font-semibold"
                  >
                    {signingIn
                      ? pick("Đang mở sổ chi tiêu...", "Signing in...")
                      : pick("Đăng nhập", "Sign in")}
                  </Button>
                </form>
              )}

              {/* Subtle 1-button Portfolio Showcase entry (strictly separated 2nd layer) */}
              <div className="pt-2 text-center">
                <button
                  type="button"
                  onClick={() => void handleLaunchDemo()}
                  disabled={launchingDemo || startingGuest}
                  data-testid="launch-live-demo-btn"
                  className="inline-flex min-h-[44px] items-center justify-center gap-2 rounded-full border border-transparent px-3.5 text-xs font-medium text-[var(--fg-muted)] transition-colors hover:border-[var(--border-hairline)] hover:bg-[var(--bg-elevated)] hover:text-[var(--fg-primary)] disabled:opacity-50"
                >
                  <Terminal className="h-3.5 w-3.5 shrink-0" />
                  <span>
                    {launchingDemo
                      ? pick("Đang mở Demo Kỹ sư AI...", "Loading AI Engineer Demo...")
                      : pick("Xem Demo Kỹ sư AI", "View AI Engineer Demo")}
                  </span>
                </button>
              </div>
            </div>

            {error && (
              <p className="rounded-[12px] border border-[var(--accent-warn)]/40 bg-[var(--accent-warn-soft)] px-3.5 py-2.5 text-xs text-[var(--accent-warn)]">
                {error}
              </p>
            )}
          </div>
        </div>

        {/* 3 Plain Human Trust Statements */}
        <div className="mt-5 overflow-hidden rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] divide-y divide-[var(--border-hairline)]">
          <div className="flex items-start gap-3 px-4 py-3.5">
            <Shield className="mt-0.5 h-4 w-4 shrink-0 text-[var(--accent-safe)]" />
            <div className="min-w-0">
              <p className="text-xs font-semibold text-[var(--fg-primary)]">
                {pick("Không cần mật khẩu ngân hàng", "No bank passwords required")}
              </p>
              <p className="mt-0.5 text-xs text-[var(--fg-secondary)]">
                {pick(
                  "Bạn không phải liên kết tài khoản hay cấp quyền đăng nhập ngân hàng.",
                  "Never link bank credentials — your accounts stay completely under your control."
                )}
              </p>
            </div>
          </div>

          <div className="flex items-start gap-3 px-4 py-3.5">
            <ArrowLeftRight className="mt-0.5 h-4 w-4 shrink-0 text-[var(--fg-primary)]" />
            <div className="min-w-0">
              <p className="text-xs font-semibold text-[var(--fg-primary)]">
                {pick(
                  "Tự động gom tiền Yên (¥) & VND (₫)",
                  "Auto-combines Yen (¥) & VND (₫)"
                )}
              </p>
              <p className="mt-0.5 text-xs text-[var(--fg-secondary)]">
                {pick(
                  "Chi ở Tokyo hay gửi tiền về Việt Nam đều quy đổi rõ ràng về một con số.",
                  "Track spending in Japan and Vietnam side by side with clear conversion."
                )}
              </p>
            </div>
          </div>

          <div className="flex items-start gap-3 px-4 py-3.5">
            <Scale className="mt-0.5 h-4 w-4 shrink-0 text-[var(--accent-safe)]" />
            <div className="min-w-0">
              <p className="text-xs font-semibold text-[var(--fg-primary)]">
                {pick(
                  "Mọi thao tác đều hỏi xác nhận trước",
                  "Every ledger change asks your confirmation first"
                )}
              </p>
              <p className="mt-0.5 text-xs text-[var(--fg-secondary)]">
                {pick(
                  "Hóa đơn, sao kê hay tin nhắn ghi chi tiêu đều hiện thẻ xem trước rõ ràng — không cảnh báo đỏ, không áp lực.",
                  "Receipts, CSV/PDF statements, and quick notes always preview before saving — zero guilt."
                )}
              </p>
            </div>
          </div>
        </div>
      </main>
    </div>
  );
}
