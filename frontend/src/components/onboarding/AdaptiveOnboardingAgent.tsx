"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import { Loader2 } from "lucide-react";
import { OnboardingQuestionView } from "@/components/onboarding/OnboardingQuestionView";
import { OnboardingSummaryView } from "@/components/onboarding/OnboardingSummaryView";
import {
  ApiError,
  commitOnboardingAgent,
  goBackOnboardingAgent,
  importStagedFromGuest,
  loginDevUser,
  startOnboardingAgent,
  submitOnboardingAgentTurn,
} from "@/lib/api";
import { useI18n } from "@/lib/i18n";
import type {
  AuthTokenResponse,
  CommitOnboardingAgentPayload,
  OnboardingAgentTurnResponse,
  OnboardingResponse,
  UserProfile,
} from "@/lib/types";

export interface AdaptiveOnboardingAgentProps {
  token: string;
  user: UserProfile;
  darkMode: boolean;
  onToggleTheme: () => void;
  onSignOut: () => void;
  onCompleted: (res: OnboardingResponse) => void;
  onSwitchExistingAccount: (auth: AuthTokenResponse, importedCount: number) => void;
  onToast: (text: string, tone?: "safe" | "neutral" | "warn") => void;
}

export function AdaptiveOnboardingAgent({
  token,
  user,
  darkMode,
  onToggleTheme,
  onSignOut,
  onCompleted,
  onSwitchExistingAccount,
  onToast,
}: AdaptiveOnboardingAgentProps) {
  const { lang, pick } = useI18n();
  const [sessionState, setSessionState] = useState<OnboardingAgentTurnResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [submittingMode, setSubmittingMode] = useState<
    "idle" | "chip" | "text" | "voice" | "files" | "skip"
  >("idle");
  const [committing, setCommitting] = useState(false);
  const [conflictEmail, setConflictEmail] = useState<string | null>(null);
  const [switchingAccount, setSwitchingAccount] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const startedLangRef = useRef<string | null>(null);

  const initSession = useCallback(
    async (targetLang: "vi" | "en") => {
      setLoading((prev) => (sessionState === null ? true : prev));
      setErrorMsg(null);
      try {
        const res = await startOnboardingAgent(token, { lang: targetLang, resume: true });
        setSessionState(res);
      } catch (err) {
        const msg =
          err instanceof Error
            ? err.message
            : pick("Không thể khởi tạo trợ lý thiết lập.", "Could not start onboarding assistant.");
        setErrorMsg(msg);
      } finally {
        setLoading(false);
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [token, pick]
  );

  // Start or resume on mount and refresh localized copy when VI/EN toggles
  useEffect(() => {
    if (startedLangRef.current === lang && sessionState !== null) return;
    startedLangRef.current = lang;
    void initSession(lang);
  }, [lang, initSession, sessionState]);

  const handleSubmitTurn = async (payload: {
    selectedOptions?: string[];
    freeText?: string;
    audio?: Blob | null;
    audioFilename?: string;
    files?: File[];
    skip?: boolean;
  }) => {
    if (!sessionState || submitting) return;
    setSubmitting(true);
    setSubmittingMode(
      payload.files && payload.files.length > 0
        ? "files"
        : payload.audio
          ? "voice"
          : payload.freeText
            ? "text"
            : payload.skip
              ? "skip"
              : "chip"
    );
    setConflictEmail(null);
    try {
      const nextState = await submitOnboardingAgentTurn(token, {
        session_id: sessionState.session_id,
        selected_options: payload.selectedOptions,
        free_text: payload.freeText,
        audio: payload.audio,
        audioFilename: payload.audioFilename,
        files: payload.files,
        skip: payload.skip,
        lang,
      });
      setSessionState(nextState);
    } catch (err) {
      if (err instanceof ApiError && err.status === 410) {
        onToast(
          pick("Phiên thiết lập đã hết hạn — đang tạo phiên mới.", "Session expired — starting fresh."),
          "warn"
        );
        const fresh = await startOnboardingAgent(token, { lang, resume: false });
        setSessionState(fresh);
      } else {
        onToast(
          err instanceof Error
            ? err.message
            : pick("Không thể gửi câu trả lời. Thử lại nhé.", "Could not submit your reply."),
          "warn"
        );
      }
    } finally {
      setSubmitting(false);
      setSubmittingMode("idle");
    }
  };

  const handleBack = async () => {
    if (!sessionState || !sessionState.can_go_back || submitting) return;
    setSubmitting(true);
    setConflictEmail(null);
    try {
      const prev = await goBackOnboardingAgent(token, sessionState.session_id);
      setSessionState(prev);
    } catch (err) {
      onToast(
        err instanceof Error
          ? err.message
          : pick("Không thể quay lại bước trước.", "Could not go back."),
        "warn"
      );
    } finally {
      setSubmitting(false);
      setSubmittingMode("idle");
    }
  };

  const handleCommit = async (payload: CommitOnboardingAgentPayload) => {
    if (committing) return;
    setCommitting(true);
    setConflictEmail(null);
    try {
      const res = await commitOnboardingAgent(token, payload);
      onCompleted(res);
    } catch (err) {
      if (err instanceof ApiError && err.status === 409 && err.code === "email_already_exists") {
        setConflictEmail(payload.claim_email ?? null);
      } else {
        onToast(
          err instanceof Error
            ? err.message
            : pick("Không thể lưu thiết lập. Vui lòng thử lại.", "Could not save setup."),
          "warn"
        );
      }
    } finally {
      setCommitting(false);
    }
  };

  const handleSwitchExistingEmail = async (email: string) => {
    if (!sessionState || switchingAccount) return;
    setSwitchingAccount(true);
    try {
      const auth = await loginDevUser({
        email,
        display_name: email.split("@")[0] || "AnFlow User",
        base_currency: "JPY",
        timezone: "Asia/Tokyo",
      });
      let importedCount = 0;
      if (sessionState.slots.statement_summary.staged_tx_count > 0) {
        const imp = await importStagedFromGuest(auth.access_token, {
          session_id: sessionState.session_id,
          guest_token: token,
        });
        importedCount = imp.imported_transactions_count;
      }
      onSwitchExistingAccount(auth, importedCount);
    } catch (err) {
      onToast(
        err instanceof Error
          ? err.message
          : pick("Không thể chuyển tài khoản.", "Could not switch account."),
        "warn"
      );
    } finally {
      setSwitchingAccount(false);
    }
  };

  if (loading || !sessionState) {
    return (
      <div className="flex min-h-dvh flex-col items-center justify-center gap-3 bg-[var(--bg-canvas)] px-4 text-center">
        {errorMsg ? (
          <div className="max-w-sm space-y-3 rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-5">
            <p className="text-sm font-medium text-[var(--fg-primary)]">{errorMsg}</p>
            <button
              type="button"
              onClick={() => void initSession(lang)}
              className="min-h-[44px] w-full rounded-full bg-[var(--fg-primary)] px-4 text-xs font-semibold text-[var(--bg-canvas)]"
            >
              {pick("Thử lại", "Try again")}
            </button>
          </div>
        ) : (
          <div className="flex items-center gap-2.5 font-mono text-xs uppercase tracking-[0.16em] text-[var(--fg-muted)]">
            <Loader2 className="h-4 w-4 animate-spin text-[var(--accent-safe)]" />
            <span>{pick("ĐANG CHUẨN BỊ ANFLOW...", "PREPARING ANFLOW...")}</span>
          </div>
        )}
      </div>
    );
  }

  if (sessionState.phase === "ready_to_confirm" && sessionState.plan) {
    return (
      <OnboardingSummaryView
        sessionId={sessionState.session_id}
        user={user}
        plan={sessionState.plan}
        coachSummaryBrief={sessionState.coach_summary_brief}
        canGoBack={sessionState.can_go_back}
        committing={committing}
        conflictEmail={conflictEmail}
        switchingAccount={switchingAccount}
        darkMode={darkMode}
        onToggleTheme={onToggleTheme}
        onSignOut={onSignOut}
        onBack={() => void handleBack()}
        onCommit={handleCommit}
        onSwitchExistingEmail={handleSwitchExistingEmail}
      />
    );
  }

  if (!sessionState.question) {
    return null;
  }

  return (
    <OnboardingQuestionView
      question={sessionState.question}
      turnCount={sessionState.turn_count}
      estimatedTotalTurns={sessionState.estimated_total_turns}
      canGoBack={sessionState.can_go_back}
      understoodPills={sessionState.understood_pills}
      voiceTranscript={sessionState.voice_transcript}
      lastUserSummary={sessionState.last_user_summary}
      lastTurnIntent={sessionState.last_turn_intent}
      warnings={sessionState.warnings}
      submitting={submitting}
      submittingMode={submittingMode}
      darkMode={darkMode}
      onToggleTheme={onToggleTheme}
      onSignOut={onSignOut}
      onBack={() => void handleBack()}
      onSubmitTurn={handleSubmitTurn}
      onToast={onToast}
    />
  );
}
