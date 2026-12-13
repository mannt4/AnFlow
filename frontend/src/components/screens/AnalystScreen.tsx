"use client";

import React, { useEffect, useRef, useState } from "react";
import { ArrowUp, ChevronDown, ChevronUp, Sparkles, Terminal } from "lucide-react";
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
import { inferQuestionLocale, useI18n } from "@/lib/i18n";
import type { AgentChatResponse, CategoryItem, UserProfile } from "@/lib/types";
import { cn } from "@/lib/utils";

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  text: string;
  response?: AgentChatResponse;
  error?: string;
}

const STARTER_CHIPS_VI = [
  "Hôm nay mình tiêu an toàn được bao nhiêu?",
  "Chi tiêu tháng này theo danh mục",
  "So sánh chi ăn uống JPY vs VND tháng này",
  "Có gói đăng ký nào sắp tự trừ tiền không?",
  "Phát hiện chi tiêu bất thường tháng này",
];

const STARTER_CHIPS_EN = [
  "How much is safe to spend today?",
  "Show my spending breakdown this month",
  "Compare my JPY vs VND spending",
  "Do I have any recurring subscriptions?",
  "Are there any unusual spending spikes?",
];

interface AnalystScreenProps {
  token: string;
  user: UserProfile;
  isSandbox: boolean;
  engineerMode: boolean;
  onToggleEngineerMode: () => void;
  baseCurrency: string;
  categories: CategoryItem[];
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
  isSandbox,
  engineerMode,
  onToggleEngineerMode,
  baseCurrency,
  categories,
  pendingQuestion,
  onPendingQuestionConsumed,
  autoExpandAutoForward = false,
  onAutoForwardConsumed,
  onUserUpdated,
  onToast,
}: AnalystScreenProps) {
  const { lang, pick } = useI18n();
  const showTelemetry = isSandbox || engineerMode;

  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [activeNodes, setActiveNodes] = useState<string[]>([]);
  const [currentNode, setCurrentNode] = useState<string | null>(null);
  const [streamToolKind, setStreamToolKind] = useState<"TYPED_TOOL" | "SAFE_SQL" | "TOOL/SQL">(
    "TOOL/SQL"
  );
  const [expandedTables, setExpandedTables] = useState<Record<string, boolean>>({});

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
      const inferredLocale = inferQuestionLocale(q, lang);

      await streamAgentChat(
        token,
        q,
        (evt) => {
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
        },
        inferredLocale
      );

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
          text: pick(
            "Không thể kết nối tới Trợ lý AI lúc này. Bạn thử lại sau nhé.",
            "Could not reach the AI Analyst right now. Please try again."
          ),
          error: showTelemetry
            ? err instanceof Error
              ? err.message
              : "Stream error"
            : undefined,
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

  const starterChips = lang === "vi" ? STARTER_CHIPS_VI : STARTER_CHIPS_EN;

  const calmStatusText =
    currentNode === "synthesizer_node"
      ? pick("Đang tổng hợp kết quả...", "Putting your summary together...")
      : pick("Đang kiểm tra sổ chi tiêu...", "Checking your spending...");

  return (
    <div className="space-y-5">
      {/* Header + Gated SSE Pipeline Strip (Recruiter/Engineer only) */}
      <section className="space-y-2.5">
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-xs font-mono font-semibold uppercase tracking-[0.12em] text-[var(--fg-primary)]">
            {pick("TRỢ LÝ AI", "AI ANALYST")}
          </h2>
          {showTelemetry && (
            <span className="micro-label">LANGGRAPH · 0% LLM MATH</span>
          )}
        </div>

        {/* Technical SSE Node Pipeline Strip — ONLY in Sandbox or Engineer Mode */}
        {showTelemetry && (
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
        )}
      </section>

      {/* Conversation Stream */}
      <section aria-label={pick("Hội thoại Trợ lý AI", "Analyst Conversation")} className="space-y-4">
        {messages.length === 0 ? (
          <div className="rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-5 space-y-2.5">
            <div className="flex items-center gap-2">
              <Sparkles className="h-4 w-4 text-[var(--accent-safe)]" />
              <span className="text-xs font-semibold text-[var(--fg-primary)]">
                {showTelemetry
                  ? pick(
                      "Trợ lý tài chính · Số liệu chính xác 100%",
                      "Financial Analyst · Verifiable Grounded Data"
                    )
                  : pick("Hỏi về chi tiêu của bạn", "Ask about your spending")}
              </span>
            </div>
            <p className="text-sm leading-relaxed text-[var(--fg-secondary)]">
              {pick(
                "Hỏi bằng tiếng Việt, tiếng Anh hoặc tiếng Nhật. Ví dụ: hôm nay tiêu an toàn được bao nhiêu, tháng này ăn uống hết bao nhiêu, hay có gói đăng ký nào sắp tự trừ tiền không.",
                "Ask in Vietnamese, English, or Japanese. Check how much is safe to spend today, compare JPY vs VND spending, or find recurring bills before they renew."
              )}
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
                ? extractMiniBarItems(resp.data, resp.table_rows, respBaseCcy, lang, categories)
                : [];
              const showSafeToSpend = Boolean(
                resp &&
                  (resp.intent === "safe_to_spend" ||
                    resp.tool_name === "calculate_safe_to_spend")
              );
              const showMiniBar = Boolean(
                resp &&
                  !showSafeToSpend &&
                  resp.tool_name !== "detect_recurring_subscriptions" &&
                  resp.tool_name !== "detect_spending_anomalies" &&
                  (resp.tool_name === "get_spending_breakdown" ||
                    miniBarItems.length > 0)
              );
              const showSubscriptions = Boolean(
                resp && resp.tool_name === "detect_recurring_subscriptions"
              );
              const showAnomalies = Boolean(
                resp && resp.tool_name === "detect_spending_anomalies"
              );
              const hasTableData = Boolean(
                resp &&
                  resp.table_columns.length > 0 &&
                  resp.table_rows.length > 0
              );
              const hasSpecializedVisual =
                showSafeToSpend || showMiniBar || showSubscriptions || showAnomalies;

              // Only auto-render table for ad-hoc tabular queries without a specialized visual card;
              // otherwise keep raw table tucked behind a subtle "Xem bảng chi tiết" toggle!
              const tableExpanded = Boolean(expandedTables[msg.id]);
              const renderTableDirectly = hasTableData && !hasSpecializedVisual;
              const showTableToggle = hasTableData && hasSpecializedVisual;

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
                  {resp && showSafeToSpend && (
                    <SafeToSpendBlock
                      data={resp.data}
                      baseCurrency={respBaseCcy}
                      showTelemetry={showTelemetry}
                    />
                  )}

                  {/* Declarative UI Block 2: InlineMiniBarChart */}
                  {resp && showMiniBar && (
                    <InlineMiniBarChart
                      items={miniBarItems}
                      title={pick("PHÂN BỔ CHI TIÊU", "SPENDING BREAKDOWN")}
                    />
                  )}

                  {/* Declarative UI Block 3: SubscriptionRadarCard */}
                  {resp && showSubscriptions && (
                    <SubscriptionRadarCard
                      data={resp.data}
                      baseCurrency={respBaseCcy}
                    />
                  )}

                  {/* Declarative UI Block 4: AnomalySignalCard */}
                  {resp && showAnomalies && (
                    <AnomalySignalCard
                      data={resp.data}
                      baseCurrency={respBaseCcy}
                      categories={categories}
                    />
                  )}

                  {/* Declarative UI Block 5: GroundedTableCard (auto for ad-hoc tables, optional toggle otherwise) */}
                  {resp && renderTableDirectly && (
                    <GroundedTableCard
                      columns={resp.table_columns}
                      rows={resp.table_rows}
                      baseCurrency={respBaseCcy}
                      categories={categories}
                    />
                  )}

                  {resp && showTableToggle && (
                    <div className="space-y-2">
                      <button
                        type="button"
                        onClick={() =>
                          setExpandedTables((prev) => ({
                            ...prev,
                            [msg.id]: !prev[msg.id],
                          }))
                        }
                        data-testid="toggle-detail-table-btn"
                        className="inline-flex min-h-[44px] items-center gap-1.5 text-xs font-medium text-[var(--fg-muted)] hover:text-[var(--fg-primary)]"
                      >
                        {tableExpanded ? (
                          <ChevronUp className="h-3.5 w-3.5" />
                        ) : (
                          <ChevronDown className="h-3.5 w-3.5" />
                        )}
                        {tableExpanded
                          ? pick("Ẩn bảng chi tiết", "Hide detail table")
                          : pick("Xem bảng chi tiết", "Show detail table")}
                      </button>

                      {tableExpanded && (
                        <GroundedTableCard
                          columns={resp.table_columns}
                          rows={resp.table_rows}
                          baseCurrency={respBaseCcy}
                          categories={categories}
                        />
                      )}
                    </div>
                  )}

                  {/* Declarative UI Block 6: ExecutionTracePill — ONLY in Sandbox or Engineer Mode */}
                  {resp && showTelemetry && <ExecutionTracePill response={resp} />}
                </article>
              );
            })}

            {/* Calm consumer streaming status line (ONLY while streaming when !showTelemetry) */}
            {streaming && !showTelemetry && (
              <div
                data-testid="analyst-calm-status"
                className="inline-flex items-center gap-2 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3.5 py-2 text-xs text-[var(--fg-secondary)]"
              >
                <span className="h-2 w-2 rounded-full bg-[var(--accent-safe)] animate-signal-dot" />
                <span>{calmStatusText}</span>
              </div>
            )}

            <div ref={endRef} />
          </div>
        )}

        {/* Thumb-friendly Starter Prompt Chips with subtle right-edge scroll fade */}
        <div className="relative">
          <div className="flex gap-2 overflow-x-auto pb-1 pr-6 no-scrollbar">
            {starterChips.map((chip) => (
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
          <div
            aria-hidden="true"
            className="pointer-events-none absolute inset-y-0 right-0 w-8 bg-gradient-to-l from-[var(--bg-canvas)] to-transparent"
          />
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
            placeholder={pick(
              "Hỏi bằng tiếng Việt, Nhật hoặc Anh...",
              "Ask in English, Vietnamese, or Japanese..."
            )}
            data-testid="analyst-chat-input"
            disabled={streaming}
            className="min-h-[44px] border-0 bg-transparent px-0 py-0 text-sm focus-visible:border-0"
          />
          <Button
            type="submit"
            size="icon"
            disabled={streaming || !input.trim()}
            aria-label={pick("Gửi câu hỏi", "Send question")}
            data-testid="analyst-chat-submit"
            className="shrink-0"
          >
            <ArrowUp className="h-4 w-4" />
          </Button>
        </form>
      </section>

      {/* Auto-Forward Setup (Collapsible, beginner-friendly & honest about VN banks) */}
      <AutoForwardSetup
        token={token}
        user={user}
        autoExpand={autoExpandAutoForward}
        onAutoExpandConsumed={onAutoForwardConsumed}
        onUserUpdated={onUserUpdated}
        onToast={onToast}
      />

      {/* Subtle Opt-in Engineer Mode Switch (ONLY for real users; Sandbox already shows telemetry) */}
      {!isSandbox && (
        <div className="flex items-center justify-between gap-3 rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-4 py-3">
          <div className="flex min-w-0 items-center gap-2.5">
            <Terminal className="h-4 w-4 shrink-0 text-[var(--fg-muted)]" />
            <div className="min-w-0">
              <p className="text-xs font-medium text-[var(--fg-primary)]">
                {pick("Chế độ Kỹ sư AI", "Engineer Mode")}
              </p>
              <p className="truncate text-[11px] text-[var(--fg-muted)]">
                {pick(
                  "Hiển thị AI Telemetry, SQL trace & pipeline kỹ thuật",
                  "Show AI Telemetry, SQL trace & engineering pipeline"
                )}
              </p>
            </div>
          </div>
          <button
            type="button"
            role="switch"
            aria-checked={engineerMode}
            onClick={onToggleEngineerMode}
            data-testid="engineer-mode-toggle"
            aria-label={pick("Bật/tắt Chế độ Kỹ sư AI", "Toggle Engineer Mode")}
            className={cn(
              "relative inline-flex min-h-[44px] min-w-[52px] shrink-0 items-center justify-center focus:outline-none"
            )}
          >
            <span
              className={cn(
                "flex h-6 w-11 items-center rounded-full border p-0.5 transition-colors",
                engineerMode
                  ? "border-[var(--fg-primary)] bg-[var(--fg-primary)]"
                  : "border-[var(--border-strong)] bg-[var(--bg-subtle)]"
              )}
            >
              <span
                className={cn(
                  "h-4 w-4 rounded-full transition-transform",
                  engineerMode
                    ? "translate-x-5 bg-[var(--bg-canvas)]"
                    : "translate-x-0 bg-[var(--fg-secondary)]"
                )}
              />
            </span>
          </button>
        </div>
      )}
    </div>
  );
}
