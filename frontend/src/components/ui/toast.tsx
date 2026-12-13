"use client";

import React from "react";
import { cn } from "@/lib/utils";

export interface ToastMessage {
  id: string;
  text: string;
  tone?: "safe" | "neutral" | "warn";
}

export function MonoToastStack({
  toasts,
  onDismiss,
}: {
  toasts: ToastMessage[];
  onDismiss: (id: string) => void;
}) {
  if (toasts.length === 0) return null;

  return (
    <div
      aria-live="polite"
      className="pointer-events-none fixed inset-x-0 top-16 z-40 mx-auto flex max-w-md flex-col items-center gap-2 px-4"
    >
      {toasts.map((t) => (
        <button
          key={t.id}
          type="button"
          onClick={() => onDismiss(t.id)}
          className={cn(
            "pointer-events-auto inline-flex items-center gap-2 rounded-full border border-[var(--border-strong)] bg-[var(--fg-primary)] px-4 py-2 font-mono text-[11px] uppercase tracking-[0.12em] text-[var(--bg-canvas)] transition-opacity"
          )}
        >
          <span
            className={cn(
              "h-2 w-2 shrink-0 rounded-full",
              t.tone === "safe" && "bg-[var(--accent-safe)]",
              t.tone === "warn" && "bg-[var(--accent-warn)]",
              (!t.tone || t.tone === "neutral") && "bg-[var(--bg-canvas)]"
            )}
          />
          <span className="truncate max-w-[290px]">{t.text}</span>
        </button>
      ))}
    </div>
  );
}
