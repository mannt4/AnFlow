"use client";

import React, { useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  ArrowLeft,
  ArrowRight,
  ArrowUp,
  Check,
  FileSpreadsheet,
  Loader2,
  LogOut,
  MessageSquareText,
  Mic,
  Moon,
  Paperclip,
  Pencil,
  Shield,
  Sparkles,
  Square,
  Sun,
  X,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { useI18n } from "@/lib/i18n";
import type { OnboardingQuestionCard, UnderstoodPill } from "@/lib/types";
import { cn } from "@/lib/utils";

interface OnboardingQuestionViewProps {
  question: OnboardingQuestionCard;
  turnCount: number;
  estimatedTotalTurns: number;
  canGoBack: boolean;
  understoodPills: UnderstoodPill[];
  voiceTranscript?: string | null;
  lastUserSummary?: string | null;
  lastTurnIntent?: string | null;
  warnings: string[];
  submitting: boolean;
  submittingMode?: "idle" | "chip" | "text" | "voice" | "files" | "skip";
  darkMode: boolean;
  onToggleTheme: () => void;
  onSignOut: () => void;
  onBack: () => void;
  onSubmitTurn: (payload: {
    selectedOptions?: string[];
    freeText?: string;
    audio?: Blob | null;
    audioFilename?: string;
    files?: File[];
    skip?: boolean;
  }) => Promise<void>;
  onToast: (text: string, tone?: "safe" | "neutral" | "warn") => void;
}

const MAX_FILES = 3;

function inferAudioFilename(mimeType: string): string {
  const low = (mimeType || "").toLowerCase();
  if (low.includes("webm")) return "onboarding-voice.webm";
  if (low.includes("mp4") || low.includes("m4a") || low.includes("aac")) {
    return "onboarding-voice.mp4";
  }
  if (low.includes("ogg")) return "onboarding-voice.ogg";
  return "onboarding-voice.wav";
}

function formatSec(sec: number): string {
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

export function OnboardingQuestionView({
  question,
  turnCount,
  estimatedTotalTurns,
  canGoBack,
  understoodPills,
  voiceTranscript,
  lastUserSummary,
  lastTurnIntent,
  warnings,
  submitting,
  submittingMode = "idle",
  darkMode,
  onToggleTheme,
  onSignOut,
  onBack,
  onSubmitTurn,
  onToast,
}: OnboardingQuestionViewProps) {
  const { lang, toggleLang, pick } = useI18n();
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [freeText, setFreeText] = useState("");
  const [attachedFiles, setAttachedFiles] = useState<File[]>([]);
  const [isRecording, setIsRecording] = useState(false);
  const [recordSec, setRecordSec] = useState(0);

  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const textInputRef = useRef<HTMLInputElement | null>(null);
  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null);

  // Reset per-screen inputs whenever the question changes
  useEffect(() => {
    setSelectedIds([]);
    setFreeText("");
    setAttachedFiles([]);
  }, [question.question_id, turnCount]);

  // Clean up audio stream on unmount
  useEffect(() => {
    return () => {
      if (timerRef.current) clearInterval(timerRef.current);
      if (streamRef.current) {
        streamRef.current.getTracks().forEach((t) => t.stop());
      }
    };
  }, []);

  const stepNumber = turnCount + 1;
  const totalEst = Math.max(stepNumber, estimatedTotalTurns);
  const progressPct = Math.min(96, Math.round((stepNumber / Math.max(totalEst, 1)) * 100));

  const handleChipClick = (optionId: string) => {
    if (submitting || isRecording) return;
    if (question.selection_mode === "single") {
      void onSubmitTurn({
        selectedOptions: [optionId],
        freeText: freeText.trim() || undefined,
        files: attachedFiles.length > 0 ? attachedFiles : undefined,
      });
      return;
    }
    setSelectedIds((prev) =>
      prev.includes(optionId) ? prev.filter((id) => id !== optionId) : [...prev, optionId]
    );
  };

  const handleFilesSelected = (e: React.ChangeEvent<HTMLInputElement>) => {
    const incoming = Array.from(e.target.files ?? []);
    e.target.value = "";
    if (incoming.length === 0) return;

    const accepted: File[] = [];
    for (const f of incoming) {
      const low = f.name.toLowerCase();
      if (
        !low.endsWith(".csv") &&
        !low.endsWith(".tsv") &&
        !low.endsWith(".xlsx") &&
        !low.endsWith(".xls") &&
        !low.endsWith(".pdf")
      ) {
        onToast(
          pick(
            "Chỉ hỗ trợ file sao kê .csv, .xlsx/.xls hoặc .pdf.",
            "Only .csv, .xlsx/.xls, or .pdf files are supported."
          ),
          "warn"
        );
        continue;
      }
      accepted.push(f);
    }

    setAttachedFiles((prev) => {
      const merged = [...prev];
      for (const f of accepted) {
        if (merged.length >= MAX_FILES) {
          onToast(
            pick(
              `Tối đa ${MAX_FILES} file sao kê mỗi lượt.`,
              `Maximum ${MAX_FILES} statement files per turn.`
            ),
            "warn"
          );
          break;
        }
        if (!merged.some((x) => x.name === f.name && x.size === f.size)) {
          merged.push(f);
        }
      }
      return merged;
    });
  };

  const stopRecordingTracks = () => {
    if (timerRef.current) {
      clearInterval(timerRef.current);
      timerRef.current = null;
    }
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((t) => t.stop());
      streamRef.current = null;
    }
  };

  const handleToggleVoice = async () => {
    if (submitting) return;
    if (isRecording) {
      if (mediaRecorderRef.current && mediaRecorderRef.current.state !== "inactive") {
        mediaRecorderRef.current.stop();
      }
      setIsRecording(false);
      stopRecordingTracks();
      return;
    }

    if (
      typeof navigator === "undefined" ||
      !navigator.mediaDevices?.getUserMedia ||
      typeof MediaRecorder === "undefined"
    ) {
      onToast(
        pick(
          "Trình duyệt chưa hỗ trợ ghi âm trực tiếp — bạn hãy gõ hoặc chọn nút nhanh nhé.",
          "Voice recording is unavailable in this browser — type or tap a quick chip instead."
        ),
        "warn"
      );
      return;
    }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      streamRef.current = stream;
      chunksRef.current = [];
      const recorder = new MediaRecorder(stream);
      mediaRecorderRef.current = recorder;

      recorder.ondataavailable = (ev) => {
        if (ev.data && ev.data.size > 0) chunksRef.current.push(ev.data);
      };
      recorder.onstop = () => {
        const mime = recorder.mimeType || "audio/webm";
        const blob = new Blob(chunksRef.current, { type: mime });
        stopRecordingTracks();
        setIsRecording(false);
        setRecordSec(0);
        if (blob.size > 0) {
          void onSubmitTurn({
            selectedOptions: selectedIds.length > 0 ? selectedIds : undefined,
            freeText: freeText.trim() || undefined,
            audio: blob,
            audioFilename: inferAudioFilename(mime),
            files: attachedFiles.length > 0 ? attachedFiles : undefined,
          });
        }
      };

      recorder.start();
      setIsRecording(true);
      setRecordSec(0);
      timerRef.current = setInterval(() => {
        setRecordSec((s) => s + 1);
      }, 1000);
    } catch {
      stopRecordingTracks();
      setIsRecording(false);
      onToast(
        pick(
          "Không thể truy cập micro. Hãy cấp quyền micro hoặc gõ câu trả lời.",
          "Could not access microphone. Please allow mic permission or type your reply."
        ),
        "warn"
      );
    }
  };

  const canSend =
    !submitting &&
    !isRecording &&
    (selectedIds.length > 0 || freeText.trim().length > 0 || attachedFiles.length > 0);

  const handlePillQuickEdit = (slot: string) => {
    if (submitting || isRecording || slot === "statement") return;
    const prefillsVi: Record<string, string> = {
      income: "Sửa thu nhập thành ",
      fixed_obligations: "Sửa khoản cố định: ",
      payment_rails: "Sửa kênh thanh toán: ",
      savings_goal: "Sửa mục tiêu tiết kiệm thành ",
      life_situation: "Đổi nhóm hồ sơ thành ",
    };
    const prefillsEn: Record<string, string> = {
      income: "Update income to ",
      fixed_obligations: "Update fixed bills: ",
      payment_rails: "Update accounts: ",
      savings_goal: "Update savings target to ",
      life_situation: "Change profile to ",
    };
    const prefix =
      lang === "vi"
        ? (prefillsVi[slot] ?? "Sửa lại thông tin: ")
        : (prefillsEn[slot] ?? "Update info: ");
    setFreeText(prefix);
    requestAnimationFrame(() => {
      textInputRef.current?.focus();
    });
  };

  const thinkingLabel =
    submittingMode === "files"
      ? pick("Đang đọc sao kê CSV/PDF trong RAM...", "Analyzing CSV/PDF statement in RAM...")
      : submittingMode === "voice"
        ? pick("Đang chuyển giọng nói & phân tích...", "Transcribing voice & analyzing...")
        : submittingMode === "text"
          ? pick("AnFlow đang phân tích câu trả lời...", "AnFlow is analyzing your reply...")
          : pick("Đang chuẩn bị câu tiếp theo...", "Preparing your next step...");

  const handleSubmitForm = (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    if (!canSend) return;
    void onSubmitTurn({
      selectedOptions: selectedIds.length > 0 ? selectedIds : undefined,
      freeText: freeText.trim() || undefined,
      files: attachedFiles.length > 0 ? attachedFiles : undefined,
    });
  };

  return (
    <div className="flex min-h-dvh flex-col bg-[var(--bg-canvas)] text-[var(--fg-primary)]">
      {/* SLIM TOP BAR WITH PROGRESS & BACK */}
      <header className="sticky top-0 z-20 border-b border-[var(--border-hairline)] bg-[var(--bg-canvas)]/95 backdrop-blur-sm">
        <div className="mx-auto flex h-14 w-full max-w-xl items-center justify-between gap-2 px-4">
          <div className="flex items-center gap-1.5">
            {canGoBack ? (
              <button
                type="button"
                onClick={onBack}
                disabled={submitting}
                data-testid="onboarding-back-btn"
                aria-label={pick("Quay lại bước trước", "Go back one step")}
                className="inline-flex min-h-[44px] items-center gap-1 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3 text-xs font-medium text-[var(--fg-secondary)] transition-colors hover:border-[var(--border-strong)] hover:text-[var(--fg-primary)] disabled:opacity-40"
              >
                <ArrowLeft className="h-3.5 w-3.5" />
                <span>{pick("Quay lại", "Back")}</span>
              </button>
            ) : (
              <div className="flex items-center gap-2 pl-1">
                <span className="h-2 w-2 rounded-full bg-[var(--accent-safe)]" />
                <span className="font-mono text-xs font-semibold tracking-[0.18em]">ANFLOW</span>
              </div>
            )}
          </div>

          <span
            data-testid="onboarding-step-indicator"
            className="money-num text-[11px] font-medium uppercase tracking-[0.12em] text-[var(--fg-muted)]"
          >
            {pick(`CÂU ${stepNumber} / ~${totalEst}`, `STEP ${stepNumber} / ~${totalEst}`)}
          </span>

          <div className="flex items-center gap-1">
            <button
              type="button"
              onClick={toggleLang}
              data-testid="lang-toggle-btn"
              className="flex min-h-[44px] items-center gap-0.5 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-2.5 font-mono text-[10px] font-medium tracking-[0.06em] transition-colors hover:border-[var(--border-strong)]"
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
              className="flex min-h-[44px] min-w-[44px] items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-secondary)] hover:border-[var(--border-strong)] hover:text-[var(--fg-primary)]"
            >
              {darkMode ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
            </button>
            <button
              type="button"
              onClick={onSignOut}
              aria-label={pick("Thoát", "Exit")}
              className="flex min-h-[44px] min-w-[44px] items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-secondary)] hover:border-[var(--border-strong)] hover:text-[var(--fg-primary)]"
            >
              <LogOut className="h-4 w-4" />
            </button>
          </div>
        </div>
        {/* Hairline Progress Track */}
        <div className="h-[2px] w-full bg-[var(--bg-subtle)]">
          <div
            style={{ width: `${progressPct}%` }}
            className="h-full bg-[var(--fg-primary)] transition-all duration-300 ease-out"
          />
        </div>
      </header>

      {/* MAIN SINGLE-QUESTION FOCUS STAGE */}
      <main className="mx-auto flex w-full max-w-xl flex-1 flex-col justify-between px-4 py-6 sm:py-8">
        <div className="space-y-6">
          {/* LIVE UNDERSTOOD PILLS STRIP ("AnFlow đã ghi nhận" — tap to quick-edit) */}
          {understoodPills.length > 0 && (
            <div data-testid="understood-pills-strip" className="space-y-2">
              <div className="flex items-center justify-between gap-2">
                <p className="micro-label">
                  {pick("ANFLOW ĐÃ GHI NHẬN", "ANFLOW NOTED")}
                </p>
                <span className="text-[10px] text-[var(--fg-muted)]">
                  {pick("Chạm thẻ để sửa nhanh", "Tap a pill to edit")}
                </span>
              </div>
              <div className="flex flex-wrap gap-1.5">
                {understoodPills.map((pill, idx) => {
                  const editable = pill.slot !== "statement";
                  if (!editable) {
                    return (
                      <span
                        key={`${pill.slot}-${idx}`}
                        data-testid={`understood-pill-${pill.slot}`}
                        className="inline-flex items-center gap-1.5 rounded-full border border-[var(--accent-safe)]/30 bg-[var(--accent-safe-soft)] px-3 py-1 text-xs"
                      >
                        <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-[var(--accent-safe)]" />
                        <span className="text-[var(--fg-secondary)]">{pill.label}:</span>
                        <span className="money-num font-semibold text-[var(--fg-primary)]">
                          {pill.value}
                        </span>
                      </span>
                    );
                  }
                  return (
                    <button
                      key={`${pill.slot}-${idx}`}
                      type="button"
                      disabled={submitting || isRecording}
                      onClick={() => handlePillQuickEdit(pill.slot)}
                      data-testid={`understood-pill-${pill.slot}`}
                      title={pick("Chạm để sửa thông tin này", "Tap to edit this detail")}
                      className="group inline-flex items-center gap-1.5 rounded-full border border-[var(--accent-safe)]/30 bg-[var(--accent-safe-soft)] px-3 py-1 text-xs transition-colors hover:border-[var(--fg-primary)] disabled:opacity-60"
                    >
                      <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-[var(--accent-safe)]" />
                      <span className="text-[var(--fg-secondary)]">{pill.label}:</span>
                      <span className="money-num font-semibold text-[var(--fg-primary)]">
                        {pill.value}
                      </span>
                      <Pencil className="h-2.5 w-2.5 text-[var(--fg-muted)] opacity-60 transition-opacity group-hover:opacity-100" />
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          {/* QUESTION HEADER */}
          <section
            key={`${question.question_id}-${turnCount}`}
            className="space-y-3 pt-1"
          >
            <div className="flex items-center gap-2">
              <span className="h-1.5 w-1.5 rounded-full bg-[var(--accent-safe)]" />
              <span className="micro-label">{question.eyebrow}</span>
            </div>

            {/* LAST EXCHANGE CONTEXT STRIP (keeps thread clear on questions / corrections / free text) */}
            {lastUserSummary && !voiceTranscript && (
              <div
                data-testid="onboarding-last-exchange"
                className="inline-flex max-w-full items-center gap-2 rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3 py-1.5 text-xs text-[var(--fg-secondary)]"
              >
                <MessageSquareText className="h-3.5 w-3.5 shrink-0 text-[var(--fg-muted)]" />
                <span className="truncate">
                  <span className="font-medium text-[var(--fg-muted)]">
                    {lastTurnIntent === "ask_question"
                      ? pick("Bạn vừa hỏi: ", "You asked: ")
                      : pick("Bạn vừa chia sẻ: ", "You shared: ")}
                  </span>
                  <span className="italic">&ldquo;{lastUserSummary}&rdquo;</span>
                </span>
              </div>
            )}

            {question.assistant_ack && (
              <div
                data-testid="onboarding-assistant-ack"
                className={cn(
                  "text-sm leading-relaxed",
                  lastTurnIntent === "ask_question"
                    ? "rounded-[14px] border border-[var(--accent-safe)]/30 bg-[var(--accent-safe-soft)] px-3.5 py-2.5 text-[var(--fg-primary)]"
                    : "text-[var(--fg-secondary)]"
                )}
              >
                {lastTurnIntent === "ask_question" && (
                  <span className="mb-1 inline-flex items-center gap-1 text-[11px] font-semibold uppercase tracking-[0.08em] text-[var(--accent-safe)]">
                    <Sparkles className="h-3 w-3" />
                    {pick("AnFlow giải đáp", "AnFlow explains")}
                  </span>
                )}
                <p>{question.assistant_ack}</p>
              </div>
            )}

            <h1
              data-testid="onboarding-question-text"
              className="text-2xl font-semibold leading-snug tracking-tight text-[var(--fg-primary)] sm:text-[26px]"
            >
              {question.question_text}
            </h1>

            {submitting && (
              <div
                data-testid="onboarding-thinking-state"
                className="flex items-center gap-2 rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3.5 py-2.5 text-xs text-[var(--fg-secondary)]"
              >
                <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-[var(--accent-safe)]" />
                <span>{thinkingLabel}</span>
              </div>
            )}

            {voiceTranscript && (
              <div className="inline-flex items-center gap-2 rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3 py-1.5 text-xs text-[var(--fg-secondary)]">
                <Mic className="h-3.5 w-3.5 shrink-0 text-[var(--accent-safe)]" />
                <span className="italic">&ldquo;{voiceTranscript}&rdquo;</span>
              </div>
            )}

            {warnings.length > 0 && (
              <div className="flex items-start gap-2 rounded-[12px] border border-[var(--accent-warn)]/35 bg-[var(--accent-warn-soft)] px-3.5 py-2.5 text-xs text-[var(--accent-warn)]">
                <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                <div className="space-y-0.5">
                  {warnings.map((w, idx) => (
                    <p key={idx}>{w}</p>
                  ))}
                </div>
              </div>
            )}
          </section>

          {/* LARGE QUICK-SELECT CHIPS (>= 48px touch targets) */}
          <div
            data-testid="onboarding-options-list"
            className="space-y-2.5"
          >
            {question.options.map((opt) => {
              const isSelected = selectedIds.includes(opt.id);
              return (
                <button
                  key={opt.id}
                  type="button"
                  disabled={submitting || isRecording}
                  onClick={() => handleChipClick(opt.id)}
                  data-testid={`onboarding-option-${opt.id}`}
                  className={cn(
                    "group flex min-h-[54px] w-full items-center justify-between gap-3 rounded-[14px] border px-4 py-3 text-left transition-all active:scale-[0.99] disabled:opacity-50",
                    isSelected
                      ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                      : "border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-primary)] hover:border-[var(--border-strong)] hover:bg-[var(--bg-elevated)]"
                  )}
                >
                  <div className="min-w-0 flex-1">
                    <p className="text-sm font-medium leading-snug">{opt.label}</p>
                    {opt.sublabel && (
                      <p
                        className={cn(
                          "mt-0.5 text-xs leading-snug",
                          isSelected ? "opacity-80" : "text-[var(--fg-muted)]"
                        )}
                      >
                        {opt.sublabel}
                      </p>
                    )}
                  </div>
                  <span
                    className={cn(
                      "flex h-6 w-6 shrink-0 items-center justify-center rounded-full border transition-colors",
                      isSelected
                        ? "border-current bg-transparent"
                        : "border-[var(--border-strong)] text-[var(--fg-muted)] group-hover:border-[var(--fg-primary)] group-hover:text-[var(--fg-primary)]"
                    )}
                  >
                    {question.selection_mode === "multi" ? (
                      isSelected ? (
                        <Check className="h-3.5 w-3.5" />
                      ) : (
                        <span className="h-1.5 w-1.5 rounded-full bg-transparent" />
                      )
                    ) : (
                      <ArrowRight className="h-3.5 w-3.5" />
                    )}
                  </span>
                </button>
              );
            })}

            {question.selection_mode === "multi" && selectedIds.length > 0 && (
              <Button
                type="button"
                size="lg"
                disabled={submitting}
                onClick={() => handleSubmitForm()}
                data-testid="onboarding-multi-continue-btn"
                className="mt-2 w-full justify-between px-5 text-sm font-semibold"
              >
                <span>
                  {submitting
                    ? pick("Đang xử lý...", "Processing...")
                    : pick(
                        `Tiếp tục (${selectedIds.length} đã chọn)`,
                        `Continue (${selectedIds.length} selected)`
                      )}
                </span>
                {submitting ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <ArrowRight className="h-4 w-4" />
                )}
              </Button>
            )}
          </div>
        </div>

        {/* MULTIMODAL COMPOSER BAR (FREE TEXT + VOICE + OPTIONAL 1-3 CSV/PDF) */}
        <div className="mt-8 space-y-3 border-t border-[var(--border-hairline)] pt-4">
          {/* Attached CSV/PDF chips */}
          {attachedFiles.length > 0 && (
            <div data-testid="onboarding-attached-files" className="flex flex-wrap gap-1.5">
              {attachedFiles.map((file, idx) => (
                <span
                  key={`${file.name}-${idx}`}
                  className="inline-flex items-center gap-1.5 rounded-full border border-[var(--border-strong)] bg-[var(--bg-surface)] px-3 py-1 text-xs"
                >
                  <FileSpreadsheet className="h-3.5 w-3.5 shrink-0 text-[var(--accent-safe)]" />
                  <span className="max-w-[180px] truncate font-medium">{file.name}</span>
                  <button
                    type="button"
                    onClick={() =>
                      setAttachedFiles((prev) => prev.filter((_, i) => i !== idx))
                    }
                    aria-label={pick("Xóa file", "Remove file")}
                    className="ml-0.5 rounded-full p-0.5 text-[var(--fg-muted)] hover:text-[var(--fg-primary)]"
                  >
                    <X className="h-3 w-3" />
                  </button>
                </span>
              ))}
            </div>
          )}

          {/* Active voice recording banner */}
          {isRecording && (
            <div className="flex items-center justify-between rounded-[12px] border border-[var(--accent-signal)]/40 bg-[var(--bg-surface)] px-3.5 py-2.5 text-xs">
              <div className="flex items-center gap-2">
                <span className="h-2.5 w-2.5 rounded-full bg-[var(--accent-signal)] animate-signal-dot" />
                <span className="font-medium text-[var(--fg-primary)]">
                  {pick("Đang nghe...", "Listening...")}
                </span>
                <span className="money-num text-[var(--fg-muted)]">{formatSec(recordSec)}</span>
              </div>
              <button
                type="button"
                onClick={() => void handleToggleVoice()}
                className="inline-flex min-h-[36px] items-center gap-1.5 rounded-full bg-[var(--fg-primary)] px-3 text-xs font-medium text-[var(--bg-canvas)]"
              >
                <Square className="h-3 w-3 fill-current" />
                {pick("Gửi giọng nói", "Send voice")}
              </button>
            </div>
          )}

          {/* Unified Input Row */}
          <form
            onSubmit={handleSubmitForm}
            className="flex items-center gap-1.5 rounded-[16px] border border-[var(--border-strong)] bg-[var(--bg-surface)] p-1.5 focus-within:border-[var(--fg-primary)]"
          >
            {question.allow_statement_upload && (
              <>
                <input
                  ref={fileInputRef}
                  type="file"
                  accept=".csv,.tsv,.xlsx,.xls,.pdf"
                  multiple
                  onChange={handleFilesSelected}
                  data-testid="onboarding-file-input"
                  className="hidden"
                />
                <button
                  type="button"
                  disabled={submitting || isRecording || attachedFiles.length >= MAX_FILES}
                  onClick={() => fileInputRef.current?.click()}
                  data-testid="onboarding-attach-btn"
                  title={pick("Đính kèm sao kê CSV / PDF (tối đa 3 file)", "Attach CSV / PDF statements (max 3)")}
                  aria-label={pick("Đính kèm sao kê CSV / PDF", "Attach CSV or PDF statement")}
                  className="flex min-h-[44px] min-w-[44px] shrink-0 items-center justify-center rounded-[12px] text-[var(--fg-secondary)] transition-colors hover:bg-[var(--bg-subtle)] hover:text-[var(--fg-primary)] disabled:opacity-40"
                >
                  <Paperclip className="h-4 w-4" />
                </button>
              </>
            )}

            <input
              ref={textInputRef}
              type="text"
              value={freeText}
              onChange={(e) => setFreeText(e.target.value)}
              disabled={submitting || isRecording}
              data-testid="onboarding-free-text-input"
              placeholder={question.input_placeholder}
              className="min-h-[44px] min-w-0 flex-1 bg-transparent px-2 text-sm text-[var(--fg-primary)] placeholder:text-[var(--fg-muted)] focus:outline-none"
            />

            <button
              type="button"
              disabled={submitting}
              onClick={() => void handleToggleVoice()}
              data-testid="onboarding-voice-btn"
              title={pick("Nói câu trả lời bằng giọng nói", "Speak your answer")}
              aria-label={pick("Ghi âm câu trả lời", "Record voice answer")}
              className={cn(
                "flex min-h-[44px] min-w-[44px] shrink-0 items-center justify-center rounded-[12px] transition-colors",
                isRecording
                  ? "bg-[var(--accent-signal)] text-white"
                  : "text-[var(--fg-secondary)] hover:bg-[var(--bg-subtle)] hover:text-[var(--fg-primary)]"
              )}
            >
              {isRecording ? <Square className="h-4 w-4 fill-current" /> : <Mic className="h-4 w-4" />}
            </button>

            <button
              type="submit"
              disabled={!canSend}
              data-testid="onboarding-send-btn"
              aria-label={pick("Gửi câu trả lời", "Send answer")}
              className="flex min-h-[44px] min-w-[44px] shrink-0 items-center justify-center rounded-[12px] bg-[var(--fg-primary)] text-[var(--bg-canvas)] transition-opacity disabled:opacity-25"
            >
              {submitting ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <ArrowUp className="h-4 w-4" />
              )}
            </button>
          </form>

          {/* Footer Privacy + Optional Skip */}
          <div className="flex items-center justify-between gap-2 text-[11px] text-[var(--fg-muted)]">
            <span className="inline-flex items-center gap-1.5">
              <Shield className="h-3.5 w-3.5 shrink-0 text-[var(--accent-safe)]" />
              <span>
                {pick(
                  "Ẩn danh PII cục bộ · Không lưu file gốc",
                  "Local PII scrubbing · Zero raw-file retention"
                )}
              </span>
            </span>

            {question.allow_skip && (
              <button
                type="button"
                disabled={submitting || isRecording}
                onClick={() => void onSubmitTurn({ skip: true })}
                data-testid="onboarding-skip-btn"
                className="min-h-[36px] shrink-0 px-2 font-medium text-[var(--fg-secondary)] underline-offset-4 hover:text-[var(--fg-primary)] hover:underline disabled:opacity-40"
              >
                {pick("Bỏ qua", "Skip")}
              </button>
            )}
          </div>
        </div>
      </main>
    </div>
  );
}
