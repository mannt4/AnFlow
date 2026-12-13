"use client";

import React, { useState } from "react";
import { ChevronDown, ChevronUp, ShieldCheck } from "lucide-react";
import type { AgentChatResponse } from "@/lib/types";

interface ExecutionTracePillProps {
  response: AgentChatResponse;
}

export function ExecutionTracePill({ response }: ExecutionTracePillProps) {
  const [expanded, setExpanded] = useState(false);

  const label =
    response.tool_badge === "sandboxed_sql"
      ? "SANDBOXED SQL · RLS VERIFIED"
      : response.tool_badge === "typed_tool"
        ? "TYPED TOOL · 0% LLM MATH"
        : "GUIDANCE · DETERMINISTIC";

  const latencyMs = response.langfuse_metadata?.latency_ms;

  return (
    <div data-testid="genui-execution-trace" className="space-y-2">
      <button
        type="button"
        onClick={() => setExpanded((prev) => !prev)}
        className="inline-flex min-h-[44px] items-center gap-2 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3.5 py-1 font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--fg-secondary)] transition-colors hover:border-[var(--border-strong)] hover:text-[var(--fg-primary)]"
      >
        <ShieldCheck className="h-3.5 w-3.5 text-[var(--accent-safe)]" />
        <span>{label}</span>
        {latencyMs !== undefined && (
          <span className="tabular-nums text-[var(--fg-muted)]">
            · {String(latencyMs)}MS
          </span>
        )}
        {expanded ? (
          <ChevronUp className="h-3.5 w-3.5 text-[var(--fg-muted)]" />
        ) : (
          <ChevronDown className="h-3.5 w-3.5 text-[var(--fg-muted)]" />
        )}
      </button>

      {expanded && (
        <div className="rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3 font-mono text-[11px] space-y-2.5">
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            <div>
              <span className="micro-label block">TRACE ID</span>
              <span className="break-all text-[var(--fg-primary)]">
                {response.trace_id}
              </span>
            </div>
            <div>
              <span className="micro-label block">EXECUTION PATH</span>
              <span className="text-[var(--fg-primary)]">
                {response.execution_path.join(" → ")}
              </span>
            </div>
          </div>

          {response.sql_query && (
            <div>
              <span className="micro-label block mb-1">
                SQLGLOT AST + READONLY RLS QUERY (ATTEMPTS: {response.sql_attempts})
              </span>
              <pre className="overflow-x-auto rounded-[8px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-2.5 text-[11px] leading-relaxed text-[var(--fg-primary)]">
                {response.sql_query}
              </pre>
            </div>
          )}

          {response.sql_validation_log.length > 0 && (
            <div className="space-y-1">
              <span className="micro-label block">AST / RLS VALIDATION LOG</span>
              {response.sql_validation_log.map((entry, idx) => (
                <div
                  key={idx}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-[8px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-2.5 py-1.5 text-[10px]"
                >
                  <span className="text-[var(--fg-secondary)]">
                    ATTEMPT #{entry.attempt} · TABLES:{" "}
                    {entry.tables_referenced.join(", ") || "none"}
                  </span>
                  <span
                    className={
                      entry.success
                        ? "text-[var(--accent-safe)]"
                        : "text-[var(--accent-warn)]"
                    }
                  >
                    {entry.success
                      ? `OK · ${entry.row_count} ROWS`
                      : `BLOCKED (${entry.violation_code || "ERR"})`}
                  </span>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
