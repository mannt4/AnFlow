"use client";

import React, { useEffect, useRef, useState } from "react";
import {
  Check,
  ChevronDown,
  ChevronUp,
  Copy,
  ExternalLink,
  Mail,
  ShieldCheck,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { confirmEmailForwarding } from "@/lib/api";
import type { UserProfile } from "@/lib/types";
import { cn } from "@/lib/utils";

type ProviderKey = "gmail" | "proton";
type RegionKey = "japan" | "vietnam" | "both";

const FILTER_PRESETS: Record<RegionKey, { label: string; banks: string; query: string }> = {
  japan: {
    label: "Japan",
    banks: "MUFG · PayPay Card · Rakuten · SMBC · Amazon JP · Wise",
    query:
      "from:(mufg.jp OR paypay-card.co.jp OR rakuten-card.co.jp OR smbc-card.com OR amazon.co.jp OR wise.com)",
  },
  vietnam: {
    label: "Vietnam",
    banks: "VCB · TCB · MB · Grab · Shopee",
    query:
      "from:(vietcombank.com.vn OR techcombank.com.vn OR mbbank.com.vn OR grab.com OR shopee.vn)",
  },
  both: {
    label: "Both",
    banks: "Tokyo JPY + Saigon VND",
    query:
      "from:(mufg.jp OR paypay-card.co.jp OR rakuten-card.co.jp OR smbc-card.com OR amazon.co.jp OR wise.com OR vietcombank.com.vn OR techcombank.com.vn OR mbbank.com.vn OR grab.com OR shopee.vn)",
  },
};

interface AutoForwardSetupProps {
  token: string;
  user: UserProfile;
  autoExpand?: boolean;
  onAutoExpandConsumed?: () => void;
  onUserUpdated: (user: UserProfile) => void;
  onToast: (text: string, tone?: "safe" | "neutral" | "warn") => void;
}

export function AutoForwardSetup({
  token,
  user,
  autoExpand = false,
  onAutoExpandConsumed,
  onUserUpdated,
  onToast,
}: AutoForwardSetupProps) {
  const [expanded, setExpanded] = useState(
    autoExpand || user.gmail_forward_status === "pending_verification"
  );
  const [provider, setProvider] = useState<ProviderKey>("gmail");
  const [region, setRegion] = useState<RegionKey>("both");
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const sectionRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    if (autoExpand) {
      setExpanded(true);
      onAutoExpandConsumed?.();
      setTimeout(() => {
        sectionRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
      }, 60);
    }
  }, [autoExpand, onAutoExpandConsumed]);

  const handleCopy = async (text: string, key: string, toastLabel: string) => {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      // Fallback for restricted browser contexts
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      document.body.removeChild(ta);
    }
    setCopiedKey(key);
    onToast(toastLabel, "safe");
    setTimeout(() => setCopiedKey(null), 1800);
  };

  const handleConfirmForwarding = async () => {
    setConfirming(true);
    try {
      const updated = await confirmEmailForwarding(token);
      onUserUpdated(updated);
      onToast("EMAIL FORWARDING CONFIRMED · AUTO-INGEST LIVE", "safe");
    } catch (err) {
      onToast(
        err instanceof Error ? err.message.toUpperCase() : "CONFIRM FAILED",
        "warn"
      );
    } finally {
      setConfirming(false);
    }
  };

  const preset = FILTER_PRESETS[region];
  const isPending = user.gmail_forward_status === "pending_verification";
  const isVerified = user.gmail_forward_status === "verified";

  return (
    <section
      ref={sectionRef}
      aria-label="Auto-Forward Email Setup"
      className="rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] overflow-hidden"
    >
      {/* Auto-surfaced Verification Banner whenever backend captures Gmail/Proton verify email */}
      {isPending && (
        <div
          data-testid="confirm-forwarding-banner"
          className="border-b border-[var(--border-hairline)] bg-[var(--accent-safe-soft)] px-4 py-3.5 space-y-2.5"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <ShieldCheck className="h-4 w-4 text-[var(--accent-safe)]" />
              <span className="font-mono text-[11px] font-semibold uppercase tracking-[0.12em] text-[var(--accent-safe)]">
                FORWARDING VERIFICATION CAPTURED
              </span>
            </div>
            {user.gmail_verify_code && (
              <span className="money-num rounded-full border border-[var(--accent-safe)]/30 bg-[var(--bg-surface)] px-2.5 py-0.5 text-xs font-semibold text-[var(--fg-primary)]">
                CODE: {user.gmail_verify_code}
              </span>
            )}
          </div>
          <p className="text-xs leading-relaxed text-[var(--fg-secondary)]">
            Tier 0 Privacy Gate intercepted your forwarding verification email,
            extracted the confirmation token, and dropped the raw message immediately.
          </p>
          <div className="flex flex-wrap items-center gap-2">
            <Button
              type="button"
              size="sm"
              disabled={confirming}
              onClick={() => void handleConfirmForwarding()}
              data-testid="confirm-forwarding-btn"
              className="font-mono text-[11px] uppercase tracking-[0.1em]"
            >
              <Check className="h-3.5 w-3.5" />
              {confirming ? "CONFIRMING..." : "Confirm Email Forwarding"}
            </Button>
            {user.gmail_verify_url && (
              <a
                href={user.gmail_verify_url}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex min-h-[44px] items-center gap-1.5 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3.5 font-mono text-[10px] uppercase tracking-[0.1em] text-[var(--fg-secondary)] hover:border-[var(--border-strong)]"
              >
                PROVIDER LINK
                <ExternalLink className="h-3 w-3" />
              </a>
            )}
          </div>
        </div>
      )}

      {/* Collapsible Header */}
      <button
        type="button"
        onClick={() => setExpanded((prev) => !prev)}
        data-testid="toggle-autoforward-setup"
        className="flex min-h-[56px] w-full items-center justify-between gap-3 px-4 py-3 text-left hover:bg-[var(--bg-elevated)]"
      >
        <div className="flex min-w-0 items-center gap-3">
          <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-elevated)]">
            <Mail className="h-4 w-4 text-[var(--fg-primary)]" />
          </div>
          <div className="min-w-0">
            <p className="truncate text-sm font-medium text-[var(--fg-primary)]">
              Upgrade to 100% Auto-Ingest
            </p>
            <p className="font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--fg-muted)]">
              DESKTOP SETUP · ZERO BANK CREDENTIALS
            </p>
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <Badge variant={isVerified ? "safe" : isPending ? "warn" : "outline"}>
            {isVerified ? "VERIFIED" : isPending ? "VERIFY" : "OPTIONAL"}
          </Badge>
          {expanded ? (
            <ChevronUp className="h-4 w-4 text-[var(--fg-muted)]" />
          ) : (
            <ChevronDown className="h-4 w-4 text-[var(--fg-muted)]" />
          )}
        </div>
      </button>

      {expanded && (
        <div className="border-t border-[var(--border-hairline)] px-4 py-4 space-y-4">
          {/* Unique Alias Box */}
          <div className="space-y-1.5">
            <span className="micro-label block">YOUR PRIVATE INGEST ALIAS</span>
            <div className="flex items-center justify-between gap-2 rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-3.5 py-2">
              <span
                data-testid="user-ingest-alias"
                className="truncate font-mono text-xs font-medium text-[var(--fg-primary)]"
              >
                {user.ingest_email}
              </span>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() =>
                  void handleCopy(user.ingest_email, "alias", "COPIED INGEST ALIAS")
                }
                className="shrink-0 font-mono text-[10px] uppercase tracking-[0.1em]"
              >
                {copiedKey === "alias" ? (
                  <Check className="h-3.5 w-3.5 text-[var(--accent-safe)]" />
                ) : (
                  <Copy className="h-3.5 w-3.5" />
                )}
                {copiedKey === "alias" ? "COPIED" : "COPY"}
              </Button>
            </div>
          </div>

          {/* Provider Tabs: Gmail (Free) vs Proton Mail (Paid + Free Tip) */}
          <div className="space-y-2.5">
            <span className="micro-label block">EMAIL PROVIDER GUIDE</span>
            <div className="grid grid-cols-2 gap-2">
              <button
                type="button"
                onClick={() => setProvider("gmail")}
                className={cn(
                  "min-h-[44px] rounded-[12px] border px-3 py-2 text-left transition-colors",
                  provider === "gmail"
                    ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                    : "border-[var(--border-hairline)] bg-[var(--bg-elevated)] text-[var(--fg-secondary)]"
                )}
              >
                <p className="text-xs font-semibold">Gmail</p>
                <p className="font-mono text-[10px] uppercase opacity-75">
                  FREE AUTO-FORWARD
                </p>
              </button>
              <button
                type="button"
                onClick={() => setProvider("proton")}
                className={cn(
                  "min-h-[44px] rounded-[12px] border px-3 py-2 text-left transition-colors",
                  provider === "proton"
                    ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                    : "border-[var(--border-hairline)] bg-[var(--bg-elevated)] text-[var(--fg-secondary)]"
                )}
              >
                <p className="text-xs font-semibold">Proton Mail</p>
                <p className="font-mono text-[10px] uppercase opacity-75">
                  PAID · PLUS / UNLIMITED
                </p>
              </button>
            </div>

            {provider === "gmail" ? (
              <ol className="space-y-1.5 rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3.5 text-xs text-[var(--fg-secondary)] list-decimal list-inside">
                <li>
                  Open Gmail on desktop →{" "}
                  <strong className="text-[var(--fg-primary)]">
                    Settings → Forwarding and POP/IMAP
                  </strong>
                  .
                </li>
                <li>
                  Add{" "}
                  <span className="font-mono text-[var(--fg-primary)]">
                    {user.ingest_email}
                  </span>{" "}
                  — AnFlow intercepts Google&apos;s confirmation email automatically.
                </li>
                <li>
                  Create a filter using the 1-tap bank query below → select{" "}
                  <strong className="text-[var(--fg-primary)]">Forward it to</strong>{" "}
                  your AnFlow alias.
                </li>
              </ol>
            ) : (
              <div className="space-y-2.5 rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3.5 text-xs text-[var(--fg-secondary)]">
                <p>
                  <strong className="text-[var(--fg-primary)]">
                    Proton Mail Plus / Unlimited:
                  </strong>{" "}
                  Go to{" "}
                  <strong className="text-[var(--fg-primary)]">
                    Settings → Filters → Add Forwarding Rule
                  </strong>{" "}
                  and forward matching bank domains to{" "}
                  <span className="font-mono text-[var(--fg-primary)]">
                    {user.ingest_email}
                  </span>
                  .
                </p>
                <div className="rounded-[10px] border border-[var(--accent-warn)]/35 bg-[var(--accent-warn-soft)] p-2.5 text-[11px] leading-relaxed text-[var(--accent-warn)]">
                  <strong>PROTON FREE TIP:</strong> Proton Free does not allow
                  automatic email forwarding. Route MUFG / PayPay Card / bank
                  alerts to a free Gmail address and forward from Gmail to AnFlow
                  at $0, or keep using 1-tap Batch Screenshots on mobile.
                </div>
              </div>
            )}
          </div>

          {/* Region Filter Presets */}
          <div className="space-y-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="micro-label">REGION FILTER PRESET</span>
              <div className="flex items-center gap-1.5">
                {(["japan", "vietnam", "both"] as RegionKey[]).map((key) => (
                  <button
                    key={key}
                    type="button"
                    onClick={() => setRegion(key)}
                    className={cn(
                      "min-h-[44px] rounded-full border px-3.5 font-mono text-[10px] uppercase tracking-[0.1em] transition-colors",
                      region === key
                        ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                        : "border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-secondary)]"
                    )}
                  >
                    {FILTER_PRESETS[key].label}
                  </button>
                ))}
              </div>
            </div>

            <div className="rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3 space-y-2">
              <p className="font-mono text-[10px] uppercase tracking-[0.1em] text-[var(--fg-muted)]">
                {preset.banks}
              </p>
              <p className="break-all font-mono text-[11px] leading-relaxed text-[var(--fg-primary)]">
                {preset.query}
              </p>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() =>
                  void handleCopy(
                    preset.query,
                    "filter",
                    `COPIED ${preset.label.toUpperCase()} BANK FILTER`
                  )
                }
                className="w-full font-mono text-[11px] uppercase tracking-[0.1em]"
              >
                {copiedKey === "filter" ? (
                  <Check className="h-3.5 w-3.5 text-[var(--accent-safe)]" />
                ) : (
                  <Copy className="h-3.5 w-3.5" />
                )}
                {copiedKey === "filter" ? "FILTER COPIED" : "COPY 1-TAP FILTER"}
              </Button>
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
