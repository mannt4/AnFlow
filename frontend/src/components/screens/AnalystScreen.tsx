"use client";

import React, { useEffect, useRef, useState } from "react";
import { ArrowUp, Sparkles } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { SafeToSpendBlock } from "@/components/analyst/SafeToSpendBlock";
import {
  extractMiniBarItems,
  InlineMiniBarChart,
} from "@/components/analyst/InlineMiniBarChart";
import { SubscriptionRadarCard } from "@/components/analyst/SubscriptionRadarCard";
import { AnomalySignalCard } from "@/components/analyst/AnomalySignalCard";
import { GroundedTableCard } from "@/components/analyst/GroundedTableCard";
import { ExecutionTracePill } from "@/components/analyst/ExecutionTracePill";
import { AutoForwardSetup } from "@/components/analyst/AutoForwardSetup";
import { streamAgentChat } from "@/lib/api";
import type { AgentChatResponse, UserProfile } from "@/lib/types";
import { cn } from "@/lib/utils";

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  text: string;
  response?: AgentChatResponse;
  error?: string;
}

const STARTER_CHIPS = [
  "Hôm nay mình tiêu an toàn được bao nhiêu?",
  "So sánh chi ăn uống JPY vs VND tháng này",
  "Có subscription nào sắp tự trừ tiền không?",
  "Chi tiêu tháng này theo danh mục",
  "Phát hiện chi tiêu bất thường tháng này",
];

interface AnalystScreenProps {
  token: string;
  user: UserProfile;
  baseCurrency: string;
  pendingQuestion: string | null;
  onPendingQuestionConsumed: () => void;
  autoExpandAutoForward?: boolean;
  onAutoForwardConsumed?: () => void;
  onUserUpdated: (user: UserProfile) => void;
  onToast: (text: string, tone?: "safe" | "neutral" | "warn") => void;
}

export function AnalystScreen({
  token,
  user,
  baseCurrency,
  pendingQuestion,
  onPendingQuestionConsumed,
  autoExpandAutoForward = false,
  onAutoForwardConsumed,
  onUserUpdated,
  onToast,
}: AnalystScreenProps) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [activeNodes, setActiveNodes] = useState<string[]>([]);
  const [currentNode, setCurrentNode] = useState<string | null>(null);
  const [streamToolKind, setStreamToolKind] = useState<"TYPED_TOOL" | "SAFE_SQL" | "TOOL/SQL">(
    "TOOL/SQL"
  );

  const endRef = useRef<HTMLDivElement | null>(null);

  const sendQuestion = async (rawQuestion: string) => {
    const q = rawQuestion.trim();
    if (!q || streaming) return;

    const userMsg: ChatMessage = {
      id: `u-${Date.now()}`,
      role: "user",
      text: q,
    };
    setMessages((prev) => [...prev, userMsg]);
    setInput("");
    setStreaming(true);
    setActiveNodes([]);
    setCurrentNode("router_node");
    setStreamToolKind("TOOL/SQL");

    try {
      let finalResp: AgentChatResponse | null = null;

      await streamAgentChat(token, q, (evt) => {
        if (evt.event === "node") {
          setCurrentNode(evt.node);
          setActiveNodes((prev) =>
            prev.includes(evt.node) ? prev : [...prev, evt.node]
          );
          if (evt.node.includes("safe_sql")) {
            setStreamToolKind("SAFE_SQL");
          } else if (evt.node.includes("typed_tools")) {
            setStreamToolKind("TYPED_TOOL");
          }
        } else if (evt.event === "final") {
          finalResp = evt.response;
        }
      });

      if (finalResp) {
        const resp = finalResp as AgentChatResponse;
        setMessages((prev) => [
          ...prev,
          {
            id: `a-${Date.now()}`,
            role: "assistant",
            text: resp.answer,
            response: resp,
          },
        ]);
      }
    } catch (err) {
      setMessages((prev) => [
        ...prev,
        {
          id: `e-${Date.now()}`,
          role: "assistant",
          text: "Could not reach the Financial Analyst stream.",
          error: err instanceof Error ? err.message : "Stream error",
        },
      ]);
    } finally {
      setStreaming(false);
      setCurrentNode(null);
    }
  };

  useEffect(() => {
    if (pendingQuestion) {
      const q = pendingQuestion;
      onPendingQuestionConsumed();
      void sendQuestion(q);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pendingQuestion]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages.length, streaming]);

  const routerDone = activeNodes.some((n) => n.includes("router"));
  const middleDone = activeNodes.some(
    (n) => n.includes("typed_tools") || n.includes("safe_sql")
  );
  const synthDone = activeNodes.some((n) => n.includes("synthesizer"));

  return (
    <div className="space-y-5">
      {/* Header + Live Nothing-style SSE Node Pipeline Strip */}
      <section className="space-y-2.5">
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-sm font-mono uppercase tracking-[0.12em] text-[var(--fg-primary)]">
            AI FINANCIAL ANALYST
          </h2>
          <span className="micro-label">LANGGRAPH · 0% LLM MATH</span>
        </div>

        {/* Live SSE Node Pipeline Strip */}
        <div
          data-testid="sse-pipeline-strip"
          className="relative overflow-hidden rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3.5 py-2.5"
        >
          <div
            aria-hidden="true"
            className="pointer-events-none absolute inset-0 bg-dot-matrix opacity-[0.05] dark:opacity-[0.08]"
          />
          <div className="relative z-10 flex flex-wrap items-center gap-2 font-mono text-[10px] uppercase tracking-[0.12em]">
            <span className="inline-flex items-center gap-1.5">
              <span
                className={cn(
                  "h-2 w-2 rounded-full",
                  streaming && currentNode === "router_node"
                    ? "bg-[var(--accent-signal)] animate-signal-dot"
                    : routerDone
                      ? "bg-[var(--accent-safe)]"
                      : "bg-[var(--border-strong)]"
                )}
              />
              <span
                className={
                  routerDone || (streaming && currentNode === "router_node")
                    ? "text-[var(--fg-primary)] font-medium"
                    : "text-[var(--fg-muted)]"
                }
              >
                ROUTER
              </span>
            </span>

            <span className="text-[var(--fg-muted)]">→</span>

            <span className="inline-flex items-center gap-1.5">
              <span
                className={cn(
                  "h-2 w-2 rounded-full",
                  streaming &&
                    (currentNode?.includes("typed_tools") ||
                      currentNode?.includes("safe_sql"))
                    ? "bg-[var(--accent-signal)] animate-signal-dot"
                    : middleDone
                      ? "bg-[var(--accent-safe)]"
                      : "bg-[var(--border-strong)]"
                )}
              />
              <span
                className={
                  middleDone ||
                  (streaming &&
                    (currentNode?.includes("typed_tools") ||
                      currentNode?.includes("safe_sql")))
                    ? "text-[var(--fg-primary)] font-medium"
                    : "text-[var(--fg-muted)]"
                }
              >
                {streamToolKind}
              </span>
            </span>

            <span className="text-[var(--fg-muted)]">→</span>

            <span className="inline-flex items-center gap-1.5">
              <span
                className={cn(
                  "h-2 w-2 rounded-full",
                  streaming && currentNode === "synthesizer_node"
                    ? "bg-[var(--accent-signal)] animate-signal-dot"
                    : synthDone
                      ? "bg-[var(--accent-safe)]"
                      : "bg-[var(--border-strong)]"
                )}
              />
              <span
                className={
                  synthDone || (streaming && currentNode === "synthesizer_node")
                    ? "text-[var(--fg-primary)] font-medium"
                    : "text-[var(--fg-muted)]"
                }
              >
                SYNTHESIZER
              </span>
            </span>
          </div>
        </div>
      </section>

      {/* Declarative Generative UI Conversation Stream */}
      <section aria-label="Analyst Conversation" className="space-y-4">
        {messages.length === 0 ? (
          <div className="rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-5 space-y-3">
            <div className="flex items-center gap-2">
              <Sparkles className="h-4 w-4 text-[var(--accent-safe)]" />
              <span className="micro-label">DECLARATIVE GENERATIVE UI</span>
            </div>
            <p className="text-sm leading-relaxed text-[var(--fg-secondary)]">
              Ask in Vietnamese, Japanese, or English. Every number comes from
              exact Python <span className="font-mono text-[var(--fg-primary)]">Decimal</span>{" "}
              tools or AST-validated, PostgreSQL RLS read-only SQL — rendered into
              typed UI blocks with verifiable execution traces.
            </p>
          </div>
        ) : (
          <div className="space-y-4">
            {messages.map((msg) => {
              if (msg.role === "user") {
                return (
                  <div key={msg.id} className="flex justify-end">
                    <div className="max-w-[85%] rounded-[16px] rounded-br-[4px] bg-[var(--fg-primary)] px-4 py-2.5 text-sm text-[var(--bg-canvas)]">
                      {msg.text}
                    </div>
                  </div>
                );
              }

              const resp = msg.response;
              const respBaseCcy = resp?.base_currency || baseCurrency;
              const miniBarItems = resp
                ? extractMiniBarItems(resp.data, resp.table_rows, respBaseCcy)
                : [];
              const showSafeToSpend =
                resp &&
                (resp.intent === "safe_to_spend" ||
                  resp.tool_name === "calculate_safe_to_spend");
              const showMiniBar =
                resp &&
                !showSafeToSpend &&
                resp.tool_name !== "detect_recurring_subscriptions" &&
                resp.tool_name !== "detect_spending_anomalies" &&
                (resp.tool_name === "get_spending_breakdown" ||
                  miniBarItems.length > 0);
              const showSubscriptions =
                resp && resp.tool_name === "detect_recurring_subscriptions";
              const showAnomalies =
                resp && resp.tool_name === "detect_spending_anomalies";
              const showTable =
                resp &&
                resp.table_columns.length > 0 &&
                resp.table_rows.length > 0;

              return (
                <article
                  key={msg.id}
                  data-testid="analyst-assistant-msg"
                  className="rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-4 space-y-3"
                >
                  <p className="text-sm leading-relaxed text-[var(--fg-primary)]">
                    {msg.text}
                  </p>

                  {msg.error && (
                    <p className="font-mono text-xs text-[var(--accent-warn)]">
                      {msg.error}
                    </p>
                  )}

                  {/* Declarative UI Block 1: SafeToSpendBlock */}
                  {showSafeToSpend && (
                    <SafeToSpendBlock
                      data={resp.data}
                      baseCurrency={respBaseCcy}
                    />
                  )}

                  {/* Declarative UI Block 2: InlineMiniBarChart */}
                  {showMiniBar && (
                    <InlineMiniBarChart
                      items={miniBarItems}
                      title={
                        resp.tool_badge === "sandboxed_sql"
                          ? "SQL AGGREGATION BREAKDOWN"
                          : "SPENDING BREAKDOWN"
                      }
                    />
                  )}

                  {/* Declarative UI Block 3: SubscriptionRadarCard */}
                  {showSubscriptions && (
                    <SubscriptionRadarCard
                      data={resp.data}
                      baseCurrency={respBaseCcy}
                    />
                  )}

                  {/* Declarative UI Block 4: AnomalySignalCard */}
                  {showAnomalies && (
                    <AnomalySignalCard
                      data={resp.data}
                      baseCurrency={respBaseCcy}
                    />
                  )}

                  {/* Declarative UI Block 5: GroundedTableCard */}
                  {showTable && (
                    <GroundedTableCard
                      columns={resp.table_columns}
                      rows={resp.table_rows}
                      citations={resp.citations}
                      baseCurrency={respBaseCcy}
                    />
                  )}

                  {/* Declarative UI Block 6: ExecutionTracePill */}
                  {resp && <ExecutionTracePill response={resp} />}
                </article>
              );
            })}
            <div ref={endRef} />
          </div>
        )}

        {/* Thumb-friendly Starter Prompt Chips */}
        <div className="flex gap-2 overflow-x-auto pb-1 no-scrollbar">
          {STARTER_CHIPS.map((chip) => (
            <button
              key={chip}
              type="button"
              disabled={streaming}
              onClick={() => void sendQuestion(chip)}
              data-testid="analyst-starter-chip"
              className="min-h-[44px] shrink-0 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3.5 text-xs font-medium text-[var(--fg-secondary)] transition-colors hover:border-[var(--fg-primary)] hover:text-[var(--fg-primary)] disabled:opacity-50"
            >
              {chip}
            </button>
          ))}
        </div>

        {/* Analyst Chat Input Bar */}
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void sendQuestion(input);
          }}
          className="flex items-center gap-2 rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-1.5 pl-4 focus-within:border-[var(--fg-primary)]"
        >
          <Input
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder="Ask in VN, JP, or EN..."
            data-testid="analyst-chat-input"
            disabled={streaming}
            className="min-h-[44px] border-0 bg-transparent px-0 py-0 text-sm focus-visible:border-0"
          />
          <Button
            type="submit"
            size="icon"
            disabled={streaming || !input.trim()}
            aria-label="Send question"
            data-testid="analyst-chat-submit"
            className="shrink-0"
          >
            <ArrowUp className="h-4 w-4" />
          </Button>
        </form>
      </section>

      {/* Progressive Onboarding & Auto-Forward Setup (Collapsible, never blocks Day 1 mobile) */}
      <AutoForwardSetup
        token={token}
        user={user}
        autoExpand={autoExpandAutoForward}
        onAutoExpandConsumed={onAutoForwardConsumed}
        onUserUpdated={onUserUpdated}
        onToast={onToast}
      />
    </div>
  );
}
