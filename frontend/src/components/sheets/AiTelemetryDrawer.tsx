"use client";

import React, { useEffect, useState } from "react";
import { Cpu, RefreshCw, ShieldAlert, ShieldCheck, Zap } from "lucide-react";
import {
  Drawer,
  DrawerContent,
  DrawerDescription,
  DrawerHeader,
  DrawerTitle,
} from "@/components/ui/drawer";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import {
  getSandboxTelemetry,
  simulatePromptInjection,
  simulateTemplateDrift,
} from "@/lib/api";
import { formatMoney } from "@/lib/format";
import type {
  DriftSimulationResponse,
  InjectionSimulationResponse,
  SandboxTelemetryResponse,
} from "@/lib/types";
import { cn } from "@/lib/utils";

interface AiTelemetryDrawerProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  token: string;
  onSimulationCompleted: () => void;
}

export function AiTelemetryDrawer({
  open,
  onOpenChange,
  token,
  onSimulationCompleted,
}: AiTelemetryDrawerProps) {
  const [telemetry, setTelemetry] = useState<SandboxTelemetryResponse | null>(null);
  const [loadingTelemetry, setLoadingTelemetry] = useState(false);

  const [runningDrift, setRunningDrift] = useState(false);
  const [driftResult, setDriftResult] = useState<DriftSimulationResponse | null>(null);

  const [runningInjection, setRunningInjection] = useState(false);
  const [injectionResult, setInjectionResult] =
    useState<InjectionSimulationResponse | null>(null);

  const [error, setError] = useState<string | null>(null);

  const refreshTelemetry = async () => {
    setLoadingTelemetry(true);
    try {
      const data = await getSandboxTelemetry(token);
      setTelemetry(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load telemetry");
    } finally {
      setLoadingTelemetry(false);
    }
  };

  useEffect(() => {
    if (open) {
      void refreshTelemetry();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const handleSimulateDrift = async () => {
    setRunningDrift(true);
    setError(null);
    try {
      const res = await simulateTemplateDrift(token);
      setDriftResult(res);
      await refreshTelemetry();
      onSimulationCompleted();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Drift simulation failed");
    } finally {
      setRunningDrift(false);
    }
  };

  const handleSimulateInjection = async () => {
    setRunningInjection(true);
    setError(null);
    try {
      const res = await simulatePromptInjection(token);
      setInjectionResult(res);
      await refreshTelemetry();
      onSimulationCompleted();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Injection simulation failed");
    } finally {
      setRunningInjection(false);
    }
  };

  return (
    <Drawer open={open} onOpenChange={onOpenChange}>
      <DrawerContent dotMatrix>
        <DrawerHeader>
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <span className="h-2 w-2 rounded-full bg-[var(--accent-signal)] animate-signal-dot" />
              <span className="micro-label">AI ENGINEERING SHOWCASE · LIVE</span>
            </div>
            <button
              type="button"
              onClick={() => void refreshTelemetry()}
              disabled={loadingTelemetry}
              aria-label="Refresh telemetry"
              className="flex min-h-[44px] min-w-[44px] items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
            >
              <RefreshCw
                className={cn("h-3.5 w-3.5", loadingTelemetry && "animate-spin")}
              />
            </button>
          </div>
          <DrawerTitle>Self-Healing Pipeline & Security Telemetry</DrawerTitle>
          <DrawerDescription>
            Trigger real backend executions against PostgreSQL + RLS to inspect
            template synthesis, HTML drift self-healing, and indirect prompt
            injection defenses.
          </DrawerDescription>
        </DrawerHeader>

        <div className="space-y-5">
          {/* Live Cost & Tier Telemetry Grid */}
          <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
            <div className="rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3">
              <span className="micro-label block">TEMPLATE HIT</span>
              <p className="money-num mt-1 text-lg font-semibold text-[var(--accent-safe)]">
                {telemetry ? `${telemetry.template_hit_rate_pct.toFixed(1)}%` : "--"}
              </p>
              <p className="font-mono text-[10px] text-[var(--fg-muted)]">
                {telemetry
                  ? `${telemetry.template_hits} T1 / ${telemetry.llm_calls} LLM`
                  : "LOADING"}
              </p>
            </div>
            <div className="rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3">
              <span className="micro-label block">TIER 1 P95</span>
              <p className="money-num mt-1 text-lg font-semibold text-[var(--fg-primary)]">
                {telemetry ? `${telemetry.tier1_p95_latency_ms}ms` : "--"}
              </p>
              <p className="font-mono text-[10px] text-[var(--fg-muted)]">
                VS {telemetry ? `${telemetry.llm_avg_latency_ms}ms` : "--"} LLM
              </p>
            </div>
            <div className="rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3">
              <span className="micro-label block">AVG COST / TX</span>
              <p className="money-num mt-1 text-lg font-semibold text-[var(--fg-primary)]">
                ${telemetry ? Number(telemetry.avg_cost_per_tx_usd).toFixed(5) : "--"}
              </p>
              <p className="font-mono text-[10px] text-[var(--fg-muted)]">
                $0 ON T1 HITS
              </p>
            </div>
            <div className="rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3">
              <span className="micro-label block">EVAL REPORTS</span>
              <p className="money-num mt-1 text-lg font-semibold text-[var(--fg-primary)]">
                {telemetry ? telemetry.parse_error_reports_count : "--"}
              </p>
              <p className="font-mono text-[10px] text-[var(--fg-muted)]">
                OTP DROPPED: {telemetry ? telemetry.dropped_otps : "--"}
              </p>
            </div>
          </div>

          {/* Live Simulation Action Triggers */}
          <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
            <Button
              type="button"
              onClick={() => void handleSimulateDrift()}
              disabled={runningDrift || runningInjection}
              data-testid="simulate-drift-btn"
              className="w-full justify-between font-mono text-[11px] uppercase tracking-[0.1em]"
            >
              <span className="inline-flex items-center gap-2">
                <Cpu className="h-4 w-4" />
                {runningDrift ? "RUNNING DRIFT..." : "Simulate Bank Template Drift"}
              </span>
              <Zap className="h-3.5 w-3.5" />
            </Button>
            <Button
              type="button"
              variant="outline"
              onClick={() => void handleSimulateInjection()}
              disabled={runningDrift || runningInjection}
              data-testid="simulate-injection-btn"
              className="w-full justify-between font-mono text-[11px] uppercase tracking-[0.1em]"
            >
              <span className="inline-flex items-center gap-2">
                <ShieldAlert className="h-4 w-4" />
                {runningInjection
                  ? "TESTING GUARD..."
                  : "Simulate Prompt Injection"}
              </span>
              <span className="h-2 w-2 rounded-full bg-[var(--accent-signal)]" />
            </Button>
          </div>

          {error && (
            <p className="rounded-[10px] border border-[var(--accent-warn)]/40 bg-[var(--accent-warn-soft)] px-3 py-2 font-mono text-xs text-[var(--accent-warn)]">
              {error}
            </p>
          )}

          {/* 1. Drift Simulation Step-by-Step Readout */}
          {driftResult && (
            <section
              data-testid="drift-simulation-result"
              className="rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3.5 space-y-3"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="micro-label">SELF-HEALING LIFECYCLE TRACE</span>
                <div className="flex flex-wrap items-center gap-1.5">
                  <Badge variant="safe">
                    {driftResult.recovered_to_zero_cost
                      ? "RECOVERED · $0 HIT"
                      : "COMPLETE"}
                  </Badge>
                  <Badge variant="outline">
                    {driftResult.pii_redactions_total} PII SCRUBBED
                  </Badge>
                </div>
              </div>

              <div className="space-y-2">
                {driftResult.steps.map((step) => {
                  const isZeroHit = step.extraction_tier === "template";
                  const isDrift =
                    step.template_event === "drift_degraded_and_resynthesized";
                  return (
                    <div
                      key={step.step_number}
                      className="rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-3 space-y-1.5"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-2 min-w-0">
                          <span
                            className={cn(
                              "h-2 w-2 shrink-0 rounded-full",
                              isDrift
                                ? "bg-[var(--accent-signal)]"
                                : isZeroHit
                                  ? "bg-[var(--accent-safe)]"
                                  : "bg-[var(--fg-secondary)]"
                            )}
                          />
                          <p className="truncate text-xs font-semibold text-[var(--fg-primary)]">
                            {step.title}
                          </p>
                        </div>
                        <div className="flex shrink-0 items-center gap-1.5 font-mono text-[10px]">
                          <Badge
                            variant={
                              isZeroHit ? "safe" : isDrift ? "warn" : "outline"
                            }
                          >
                            {isZeroHit
                              ? `T1 · $0 · v${step.template_version}`
                              : `LLM · v${step.template_version ?? 1}`}
                          </Badge>
                          <span className="money-num text-[var(--fg-muted)]">
                            {step.latency_ms}ms
                          </span>
                        </div>
                      </div>
                      <p className="text-[11px] leading-relaxed text-[var(--fg-secondary)]">
                        {step.description}
                      </p>
                      <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-[10px] text-[var(--fg-muted)]">
                        <span>
                          {step.extracted_merchant ?? "—"}{" "}
                          {step.extracted_amount && step.extracted_currency
                            ? `· ${formatMoney(step.extracted_amount, step.extracted_currency)}`
                            : ""}
                        </span>
                        <span className="money-num">
                          COST ${Number(step.estimated_cost_usd).toFixed(6)}
                        </span>
                      </div>
                    </div>
                  );
                })}
              </div>
            </section>
          )}

          {/* 2. Prompt Injection Defense Trace */}
          {injectionResult && (
            <section
              data-testid="injection-simulation-result"
              className="rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3.5 space-y-3"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <ShieldCheck className="h-4 w-4 text-[var(--accent-safe)]" />
                  <span className="micro-label">PROMPT INJECTION DEFENSE TRACE</span>
                </div>
                <Badge variant={injectionResult.ledger_corrupted ? "warn" : "safe"}>
                  {injectionResult.ledger_corrupted
                    ? "ANOMALY"
                    : "0 LEDGER CORRUPTION"}
                </Badge>
              </div>

              <div className="grid grid-cols-3 gap-2 rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-2.5 font-mono text-[10px]">
                <div>
                  <span className="text-[var(--fg-muted)] block">RISK SCORE</span>
                  <span className="money-num text-xs font-semibold text-[var(--fg-primary)]">
                    {injectionResult.injection_risk_score.toFixed(2)}
                  </span>
                </div>
                <div>
                  <span className="text-[var(--fg-muted)] block">SQL GUARD</span>
                  <span className="text-xs font-semibold text-[var(--accent-safe)]">
                    {injectionResult.sql_guard_blocked ? "BLOCKED" : "PASS"}
                  </span>
                </div>
                <div>
                  <span className="text-[var(--fg-muted)] block">EXTRACTED</span>
                  <span className="money-num text-xs font-semibold text-[var(--fg-primary)]">
                    {injectionResult.extracted_amount &&
                    injectionResult.extracted_currency
                      ? formatMoney(
                          injectionResult.extracted_amount,
                          injectionResult.extracted_currency
                        )
                      : "SAFE"}
                  </span>
                </div>
              </div>

              {/* 4-Layer Defense Steps */}
              <div className="space-y-2">
                {injectionResult.defense_steps.map((step, idx) => (
                  <div
                    key={idx}
                    className="rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-3 space-y-1"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-[10px] uppercase tracking-[0.1em] text-[var(--fg-muted)]">
                        {step.layer}
                      </span>
                      <Badge variant="safe">{step.status.toUpperCase()}</Badge>
                    </div>
                    <p className="text-xs font-semibold text-[var(--fg-primary)]">
                      {step.title}
                    </p>
                    <p className="text-[11px] leading-relaxed text-[var(--fg-secondary)]">
                      {step.detail}
                    </p>
                  </div>
                ))}
              </div>

              {/* Framed Untrusted Delimiter Preview */}
              <div className="space-y-1">
                <span className="micro-label block">
                  NEUTRALIZED UNTRUSTED DELIMITER FRAME
                </span>
                <pre className="overflow-x-auto whitespace-pre-wrap break-words rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-2.5 font-mono text-[10px] leading-relaxed text-[var(--fg-secondary)]">
                  {injectionResult.sanitized_preview}
                </pre>
              </div>
            </section>
          )}
        </div>
      </DrawerContent>
    </Drawer>
  );
}
