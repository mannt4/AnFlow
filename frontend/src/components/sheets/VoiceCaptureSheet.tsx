"use client";

import React, { useEffect, useRef, useState } from "react";
import { Mic, Square, Send, AlertCircle } from "lucide-react";
import {
  Drawer,
  DrawerContent,
  DrawerDescription,
  DrawerHeader,
  DrawerTitle,
} from "@/components/ui/drawer";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ingestMultimodal } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
import type { IngestResult } from "@/lib/types";
import { cn } from "@/lib/utils";

interface VoiceCaptureSheetProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  token: string;
  onCaptured: (result: IngestResult) => void;
}

const VOICE_PRESETS = [
  "trưa ăn ramen 1100 yên, chuyển mẹ 5 triệu",
  "sáng uống cà phê 55k ở quận 1",
  "7-Eleven Shibuya 680 yen",
];

function createMinimalWavBlob(): Blob {
  const buffer = new ArrayBuffer(44 + 1600);
  const view = new DataView(buffer);
  const writeStr = (offset: number, str: string) => {
    for (let i = 0; i < str.length; i += 1) {
      view.setUint8(offset + i, str.charCodeAt(i));
    }
  };
  writeStr(0, "RIFF");
  view.setUint32(4, 36 + 1600, true);
  writeStr(8, "WAVE");
  writeStr(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, 8000, true);
  view.setUint32(28, 16000, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  writeStr(36, "data");
  view.setUint32(40, 1600, true);
  return new Blob([buffer], { type: "audio/wav" });
}

function inferAudioFilename(mimeType: string): string {
  const lower = (mimeType || "").toLowerCase();
  if (lower.includes("webm")) return "voice-note.webm";
  if (lower.includes("mp4") || lower.includes("m4a") || lower.includes("aac")) {
    return "voice-note.mp4";
  }
  if (lower.includes("ogg")) return "voice-note.ogg";
  return "voice-note.wav";
}

export function VoiceCaptureSheet({
  open,
  onOpenChange,
  token,
  onCaptured,
}: VoiceCaptureSheetProps) {
  const { pick } = useI18n();
  const [isRecording, setIsRecording] = useState(false);
  const [elapsedSec, setElapsedSec] = useState(0);
  const [transcriptHint, setTranscriptHint] = useState("");
  const [recordedBlob, setRecordedBlob] = useState<Blob | null>(null);
  const [micWarning, setMicWarning] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const streamRef = useRef<MediaStream | null>(null);
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const isRecordingRef = useRef(false);
  const isStartingRef = useRef(false);
  const stopOnStartRef = useRef(false);
  const holdStartedAtRef = useRef<number | null>(null);

  const clearTimer = () => {
    if (timerRef.current) {
      clearInterval(timerRef.current);
      timerRef.current = null;
    }
  };

  const stopStreams = () => {
    clearTimer();
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((t) => t.stop());
      streamRef.current = null;
    }
  };

  useEffect(() => {
    if (!open) {
      stopOnStartRef.current = true;
      isStartingRef.current = false;
      isRecordingRef.current = false;
      holdStartedAtRef.current = null;
      if (mediaRecorderRef.current && mediaRecorderRef.current.state !== "inactive") {
        try {
          mediaRecorderRef.current.stop();
        } catch {
          // ignore
        }
      }
      stopStreams();
      setIsRecording(false);
      setElapsedSec(0);
      setMicWarning(null);
    }
    return () => stopStreams();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const startRecording = async () => {
    if (isStartingRef.current || isRecordingRef.current) return;
    isStartingRef.current = true;
    stopOnStartRef.current = false;
    setMicWarning(null);
    setRecordedBlob(null);
    setElapsedSec(0);

    if (
      typeof navigator === "undefined" ||
      !navigator.mediaDevices ||
      !navigator.mediaDevices.getUserMedia ||
      typeof MediaRecorder === "undefined"
    ) {
      isStartingRef.current = false;
      holdStartedAtRef.current = null;
      setMicWarning(
        pick(
          "Trình duyệt này chưa hỗ trợ mic trực tiếp. Bạn có thể chọn hoặc gõ 1 câu mẫu bên dưới nhé.",
          "Microphone is unavailable in this browser. Pick or type a sample phrase below."
        )
      );
      return;
    }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (stopOnStartRef.current) {
        stream.getTracks().forEach((t) => t.stop());
        isStartingRef.current = false;
        return;
      }

      streamRef.current = stream;
      chunksRef.current = [];

      const mimeType = MediaRecorder.isTypeSupported("audio/webm")
        ? "audio/webm"
        : MediaRecorder.isTypeSupported("audio/mp4")
          ? "audio/mp4"
          : "";
      const recorder = mimeType
        ? new MediaRecorder(stream, { mimeType })
        : new MediaRecorder(stream);

      recorder.ondataavailable = (evt) => {
        if (evt.data.size > 0) chunksRef.current.push(evt.data);
      };
      recorder.onstop = () => {
        const resolvedMime = mimeType || recorder.mimeType || "audio/webm";
        const blob = new Blob(chunksRef.current, { type: resolvedMime });
        if (blob.size > 0) {
          setRecordedBlob(blob);
        }
        isRecordingRef.current = false;
        setIsRecording(false);
        stopStreams();
      };

      mediaRecorderRef.current = recorder;
      recorder.start();
      isStartingRef.current = false;
      isRecordingRef.current = true;
      setIsRecording(true);

      const startedAt = Date.now();
      timerRef.current = setInterval(() => {
        const sec = Math.min(10, Math.floor((Date.now() - startedAt) / 1000));
        setElapsedSec(sec);
      }, 200);
    } catch {
      isStartingRef.current = false;
      isRecordingRef.current = false;
      holdStartedAtRef.current = null;
      setMicWarning(
        pick(
          "Chưa cấp quyền micro. Bạn có thể chọn nhanh 1 câu ví dụ bên dưới để thử.",
          "Microphone permission denied or unavailable. Tap or enter a sample phrase below."
        )
      );
    }
  };

  const stopRecording = () => {
    clearTimer();
    if (isStartingRef.current) {
      stopOnStartRef.current = true;
    }
    if (mediaRecorderRef.current && mediaRecorderRef.current.state !== "inactive") {
      mediaRecorderRef.current.stop();
    } else {
      stopStreams();
    }
    isRecordingRef.current = false;
    setIsRecording(false);
  };

  const handleSubmitVoice = async (customText?: string) => {
    const hint = (customText ?? transcriptHint).trim();
    const audioBlob = recordedBlob ?? createMinimalWavBlob();
    if (!recordedBlob && !hint) {
      setMicWarning(
        pick(
          "Hãy thu âm 3 giây hoặc chọn 1 câu mẫu bên dưới.",
          "Record a 3-second clip or pick a sample phrase below."
        )
      );
      return;
    }

    setSubmitting(true);
    setMicWarning(null);
    try {
      const res = await ingestMultimodal(token, {
        channel: "voice",
        file: audioBlob,
        filename: inferAudioFilename(audioBlob.type),
        text: hint || undefined,
      });
      onCaptured(res);
      setRecordedBlob(null);
      setTranscriptHint("");
      onOpenChange(false);
    } catch (err) {
      setMicWarning(
        err instanceof Error
          ? err.message
          : pick("Không thể xử lý ghi âm.", "Could not process voice note.")
      );
    } finally {
      setSubmitting(false);
    }
  };

  const formattedTimer = `00:${String(elapsedSec).padStart(2, "0")}`;

  return (
    <Drawer open={open} onOpenChange={onOpenChange}>
      <DrawerContent dotMatrix>
        <DrawerHeader>
          <div className="flex items-center gap-2">
            <span
              className={cn(
                "h-2 w-2 rounded-full",
                isRecording
                  ? "bg-[var(--accent-signal)] animate-signal-dot"
                  : "bg-[var(--fg-muted)]"
              )}
            />
            <span className="micro-label">
              {isRecording
                ? pick("ĐANG THU ÂM", "RECORDING")
                : pick("GHI BẰNG GIỌNG NÓI · 3 GIÂY", "3S VOICE CAPTURE")}
            </span>
          </div>
          <DrawerTitle>
            {pick("Giữ để nói khoản chi", "Hold to Talk Voice Capture")}
          </DrawerTitle>
          <DrawerDescription>
            {pick(
              "Nói tự nhiên bằng tiếng Việt, tiếng Nhật hoặc tiếng Anh — AnFlow tự tách nhiều khoản Yên (¥) và VND (₫) cùng lúc.",
              "Speak naturally in Vietnamese, Japanese, or English — multiple JPY and VND expenses are split automatically."
            )}
          </DrawerDescription>
        </DrawerHeader>

        <div className="space-y-5">
          {/* Tactile Hardware Recorder Pad */}
          <div className="flex flex-col items-center justify-center rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-4 py-6">
            <p className="money-num text-3xl font-semibold tracking-wider text-[var(--fg-primary)]">
              {formattedTimer}
            </p>

            {/* Nothing Dot Waveform Strip */}
            <div className="my-4 flex items-center gap-1.5" aria-hidden="true">
              {[0, 1, 2, 3, 4, 5, 6, 7, 8].map((idx) => (
                <span
                  key={idx}
                  className={cn(
                    "w-1.5 rounded-full transition-all duration-200",
                    isRecording
                      ? idx === 4
                        ? "h-6 bg-[var(--accent-signal)]"
                        : idx % 2 === 0
                          ? "h-4 bg-[var(--fg-primary)] animate-signal-dot"
                          : "h-2.5 bg-[var(--fg-secondary)]"
                      : "h-1.5 bg-[var(--border-strong)]"
                  )}
                />
              ))}
            </div>

            <button
              type="button"
              onPointerDown={(e) => {
                if (e.pointerType === "mouse" && e.button !== 0) return;
                try {
                  e.currentTarget.setPointerCapture(e.pointerId);
                } catch {
                  // ignore
                }
                if (isRecordingRef.current || isStartingRef.current) {
                  holdStartedAtRef.current = null;
                  stopRecording();
                } else {
                  holdStartedAtRef.current = Date.now();
                  void startRecording();
                }
              }}
              onPointerUp={() => {
                if (
                  holdStartedAtRef.current !== null &&
                  Date.now() - holdStartedAtRef.current >= 350
                ) {
                  stopRecording();
                }
                holdStartedAtRef.current = null;
              }}
              onPointerCancel={() => {
                if (holdStartedAtRef.current !== null) {
                  stopRecording();
                }
                holdStartedAtRef.current = null;
              }}
              onKeyDown={(e) => {
                if (e.key === "Enter" || e.key === " ") {
                  e.preventDefault();
                  if (isRecordingRef.current || isStartingRef.current) {
                    stopRecording();
                  } else {
                    void startRecording();
                  }
                }
              }}
              aria-label={
                isRecording
                  ? pick("Dừng thu âm", "Stop recording")
                  : pick("Giữ hoặc chạm để thu âm", "Hold or tap to record")
              }
              className={cn(
                "touch-none select-none flex h-16 w-16 items-center justify-center rounded-full border transition-all active:scale-95",
                isRecording
                  ? "border-[var(--accent-signal)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                  : "border-[var(--fg-primary)] bg-[var(--bg-surface)] text-[var(--fg-primary)] hover:bg-[var(--bg-subtle)]"
              )}
            >
              {isRecording ? (
                <Square className="h-5 w-5 fill-current" />
              ) : (
                <Mic className="h-6 w-6" />
              )}
            </button>
            <p className="mt-3 text-xs font-medium text-[var(--fg-muted)]">
              {isRecording
                ? pick("Thả tay hoặc chạm để dừng", "Release or tap to stop")
                : recordedBlob
                  ? pick(
                      `Đã thu âm (${Math.max(1, Math.round(recordedBlob.size / 1024))} KB)`,
                      `Clip ready (${Math.max(1, Math.round(recordedBlob.size / 1024))} KB)`
                    )
                  : pick("Giữ hoặc chạm micro để nói", "Hold or tap microphone")}
            </p>
          </div>

          {/* Optional transcript note / quick sample utterance */}
          <div className="space-y-2">
            <label
              htmlFor="voice-transcript-hint"
              className="block text-xs font-medium text-[var(--fg-secondary)]"
            >
              {pick("Hoặc chọn / gõ câu nói mẫu", "Or try a sample phrase")}
            </label>
            <div className="flex gap-2">
              <Input
                id="voice-transcript-hint"
                value={transcriptHint}
                onChange={(e) => setTranscriptHint(e.target.value)}
                placeholder="trưa ăn ramen 1100 yên, chuyển mẹ 5 triệu"
              />
              <Button
                type="button"
                disabled={submitting}
                onClick={() => void handleSubmitVoice()}
                className="shrink-0"
              >
                <Send className="h-4 w-4" />
                {submitting ? "..." : pick("Gửi", "Send")}
              </Button>
            </div>

            <div className="flex flex-wrap gap-1.5 pt-1">
              {VOICE_PRESETS.map((sample) => (
                <button
                  key={sample}
                  type="button"
                  onClick={() => setTranscriptHint(sample)}
                  className="min-h-[44px] rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3.5 text-left text-xs text-[var(--fg-secondary)] hover:border-[var(--border-strong)] hover:text-[var(--fg-primary)]"
                >
                  {sample}
                </button>
              ))}
            </div>
          </div>

          {micWarning && (
            <div className="flex items-start gap-2 rounded-[12px] border border-[var(--accent-warn)]/35 bg-[var(--accent-warn-soft)] p-3 text-xs text-[var(--accent-warn)]">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
              <span>{micWarning}</span>
            </div>
          )}
        </div>
      </DrawerContent>
    </Drawer>
  );
}
