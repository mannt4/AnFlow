"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  ArrowRight,
  ArrowUp,
  ChevronDown,
  ChevronUp,
  Loader2,
  Mic,
  RotateCcw,
  Sparkles,
  Square,
  Terminal,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ActionProposalCard } from "@/components/analyst/ActionProposalCard";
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
import {
  getCurrentAgentThread,
  resetAgentThread,
  streamAgentChat,
  transcribeAgentVoice,
} from "@/lib/api";
import { formatMoney, toNumeric } from "@/lib/format";
import { inferQuestionLocale, useI18n } from "@/lib/i18n";
import type {
  ActionProposalCardData,
  AgentChatResponse,
  CategoryItem,
  UserProfile,
} from "@/lib/types";
import { cn } from "@/lib/utils";

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  text: string;
  response?: AgentChatResponse;
  actionProposal?: ActionProposalCardData | null;
  error?: string;
}

const STARTER_CHIPS_VI = [
  "Hôm nay tiêu an toàn được bao nhiêu?",
  "So sánh chi tiêu tháng này với tháng trước",
  "Ghi giúp mình bữa trưa 1.200 yên ở Yoshinoya",
  "Có gói đăng ký nào sắp tự trừ tiền không?",
  "Phát hiện chi tiêu bất thường tháng này",
];

const STARTER_CHIPS_EN = [
  "How much is safe to spend today?",
  "Compare my spending this month vs last month",
  "Log my ¥1,200 lunch at Yoshinoya",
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
  onWorkspaceMutated?: () => Promise<void> | void;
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
  onWorkspaceMutated,
  onToast,
}: AnalystScreenProps) {
  const { lang, pick } = useI18n();
  const showTelemetry = isSandbox || engineerMode;

  const [threadId, setThreadId] = useState<string | null>(null);
  const [loadingThread, setLoadingThread] = useState(true);
  const [resettingThread, setResettingThread] = useState(false);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [streamingText, setStreamingText] = useState("");
  const [activeNodes, setActiveNodes] = useState<string[]>([]);
  const [currentNode, setCurrentNode] = useState<string | null>(null);
  const [streamToolKind, setStreamToolKind] = useState<
    "TYPED_TOOL" | "ACTION_CARD" | "SAFE_SQL" | "TOOL/SQL"
  >("TOOL/SQL");
  const [expandedTables, setExpandedTables] = useState<Record<string, boolean>>({});

  // Inline voice recording state
  const [recording, setRecording] = useState(false);
  const [transcribing, setTranscribing] = useState(false);
  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const audioChunksRef = useRef<Blob[]>([]);
  const streamRef = useRef<MediaStream | null>(null);

  const endRef = useRef<HTMLDivElement | null>(null);

  // Hydrate persistent multi-turn thread & live ActionProposalCard states on mount
  useEffect(() => {
    let cancelled = false;
    const hydrate = async () => {
      setLoadingThread(true);
      try {
        const thread = await getCurrentAgentThread(token);
        if (cancelled) return;
        setThreadId(thread.id);
        setMessages(
          thread.messages.map((m) => ({
            id: m.id,
            role: m.role,
            text: m.content,
            response: m.payload ?? undefined,
            actionProposal: m.action_proposal ?? m.payload?.action_proposal ?? null,
          }))
        );
      } catch {
        // Non-fatal: start fresh in memory if hydration fails
      } finally {
        if (!cancelled) setLoadingThread(false);
      }
    };
    void hydrate();
    return () => {
      cancelled = true;
    };
  }, [token]);

  // Clean up mic stream on unmount
  useEffect(() => {
    return () => {
      if (mediaRecorderRef.current && mediaRecorderRef.current.state !== "inactive") {
        mediaRecorderRef.current.stop();
      }
      streamRef.current?.getTracks().forEach((t) => t.stop());
    };
  }, []);

  const sendQuestion = useCallback(
    async (rawQuestion: string) => {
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
      setStreamingText("");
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
              } else if (evt.node.includes("propose_action")) {
                setStreamToolKind("ACTION_CARD");
              } else if (evt.node.includes("typed_tools")) {
                setStreamToolKind("TYPED_TOOL");
              }
            } else if (evt.event === "answer_delta") {
              setStreamingText((prev) => prev + evt.delta);
            } else if (evt.event === "final") {
              finalResp = evt.response;
            }
          },
          inferredLocale,
          threadId
        );

        if (finalResp) {
          const resp = finalResp as AgentChatResponse;
          if (resp.thread_id) {
            setThreadId(resp.thread_id);
          }
          setMessages((prev) => [
            ...prev,
            {
              id: `a-${Date.now()}`,
              role: "assistant",
              text: resp.answer,
              response: resp,
              actionProposal: resp.action_proposal ?? null,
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
              "Could not reach the AI Copilot right now. Please try again."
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
        setStreamingText("");
        setCurrentNode(null);
      }
    },
    [lang, pick, showTelemetry, streaming, threadId, token]
  );

  const handleResetThread = async () => {
    if (streaming || resettingThread) return;
    setResettingThread(true);
    try {
      const fresh = await resetAgentThread(token);
      setThreadId(fresh.id);
      setMessages([]);
      setActiveNodes([]);
      setExpandedTables({});
      onToast(
        pick("Đã mở cuộc trò chuyện mới", "Started a fresh conversation"),
        "neutral"
      );
    } catch (err) {
      onToast(
        err instanceof Error
          ? err.message
          : pick("Không thể tạo cuộc trò chuyện mới", "Could not reset thread"),
        "warn"
      );
    } finally {
      setResettingThread(false);
    }
  };

  const handleToggleVoice = async () => {
    if (streaming || transcribing) return;

    if (recording) {
      const mr = mediaRecorderRef.current;
      if (mr && mr.state !== "inactive") {
        mr.stop();
      }
      setRecording(false);
      return;
    }

    if (
      typeof window === "undefined" ||
      !navigator.mediaDevices ||
      typeof MediaRecorder === "undefined"
    ) {
      onToast(
        pick(
          "Trình duyệt này chưa hỗ trợ ghi âm trực tiếp.",
          "Voice recording is not supported in this browser."
        ),
        "warn"
      );
      return;
    }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      streamRef.current = stream;
      audioChunksRef.current = [];
      const mimeType = MediaRecorder.isTypeSupported("audio/webm")
        ? "audio/webm"
        : MediaRecorder.isTypeSupported("audio/mp4")
          ? "audio/mp4"
          : "";
      const recorder = mimeType
        ? new MediaRecorder(stream, { mimeType })
        : new MediaRecorder(stream);

      recorder.ondataavailable = (ev) => {
        if (ev.data && ev.data.size > 0) {
          audioChunksRef.current.push(ev.data);
        }
      };

      recorder.onstop = async () => {
        stream.getTracks().forEach((t) => t.stop());
        streamRef.current = null;
        const blob = new Blob(audioChunksRef.current, {
          type: mimeType || "audio/webm",
        });
        audioChunksRef.current = [];
        if (blob.size === 0) return;

        setTranscribing(true);
        try {
          const ext = (mimeType || "audio/webm").includes("mp4") ? "m4a" : "webm";
          const res = await transcribeAgentVoice(token, blob, `copilot-voice.${ext}`);
          const spoken = res.transcript.trim();
          if (spoken) {
            await sendQuestion(spoken);
          } else {
            onToast(
              pick("Chưa nghe rõ giọng nói, bạn thử nói lại nhé.", "Could not hear speech clearly."),
              "warn"
            );
          }
        } catch (err) {
          onToast(
            err instanceof Error
              ? err.message
              : pick("Không thể chuyển giọng nói thành văn bản", "Voice transcription failed"),
            "warn"
          );
        } finally {
          setTranscribing(false);
        }
      };

      mediaRecorderRef.current = recorder;
      recorder.start();
      setRecording(true);
    } catch {
      onToast(
        pick(
          "Không thể mở micro. Bạn kiểm tra quyền micro của trình duyệt nhé.",
          "Microphone access denied. Check browser microphone permissions."
        ),
        "warn"
      );
    }
  };

  const handleProposalUpdated = (msgId: string, updated: ActionProposalCardData) => {
    setMessages((prev) =>
      prev.map((m) =>
        m.id === msgId
          ? {
              ...m,
              actionProposal: updated,
              response: m.response
                ? { ...m.response, action_proposal: updated }
                : m.response,
            }
          : m
      )
    );
  };

  const handleProposalConfirmed = async () => {
    if (onWorkspaceMutated) {
      await onWorkspaceMutated();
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
  }, [messages.length, streaming, streamingText]);

  const routerDone = activeNodes.some((n) => n.includes("router"));
  const middleDone = activeNodes.some(
    (n) =>
      n.includes("typed_tools") ||
      n.includes("safe_sql") ||
      n.includes("propose_action")
  );
  const synthDone = activeNodes.some((n) => n.includes("synthesizer"));

  const starterChips = lang === "vi" ? STARTER_CHIPS_VI : STARTER_CHIPS_EN;

  const calmStatusText =
    currentNode === "propose_action_node"
      ? pick("Đang chuẩn bị thẻ xác nhận...", "Preparing confirmation card...")
      : currentNode === "synthesizer_node"
        ? pick("Đang tổng hợp kết quả...", "Putting your summary together...")
        : pick("Đang kiểm tra sổ chi tiêu...", "Checking your spending...");

  return (
    <div className="space-y-5">
      {/* Header + Reset Thread + Gated SSE Pipeline Strip */}
      <section className="space-y-2.5">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <h2 className="text-xs font-mono font-semibold uppercase tracking-[0.12em] text-[var(--fg-primary)]">
              {pick("TRỢ LÝ AI", "AI COPILOT")}
            </h2>
            {showTelemetry && (
              <span className="hidden micro-label sm:inline">
                LANGGRAPH · 0% LLM MATH
              </span>
            )}
          </div>

          <button
            type="button"
            disabled={streaming || resettingThread}
            onClick={() => void handleResetThread()}
            data-testid="analyst-new-chat-btn"
            className="inline-flex min-h-[44px] items-center gap-1.5 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3 text-xs font-medium text-[var(--fg-secondary)] transition-colors hover:border-[var(--border-strong)] hover:text-[var(--fg-primary)] disabled:opacity-50"
          >
            {resettingThread ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <RotateCcw className="h-3.5 w-3.5" />
            )}
            <span>{pick("Cuộc trò chuyện mới", "New chat")}</span>
          </button>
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
                        currentNode?.includes("safe_sql") ||
                        currentNode?.includes("propose_action"))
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
                        currentNode?.includes("safe_sql") ||
                        currentNode?.includes("propose_action")))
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
      <section
        aria-label={pick("Hội thoại Trợ lý AI", "Copilot Conversation")}
        className="space-y-4"
      >
        {loadingThread ? (
          <div className="rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-5 flex items-center gap-2.5 text-xs text-[var(--fg-muted)]">
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
            <span>{pick("Đang tải cuộc trò chuyện...", "Loading conversation...")}</span>
          </div>
        ) : messages.length === 0 ? (
          <div className="rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-5 space-y-2.5">
            <div className="flex items-center gap-2">
              <Sparkles className="h-4 w-4 text-[var(--accent-safe)]" />
              <span className="text-xs font-semibold text-[var(--fg-primary)]">
                {showTelemetry
                  ? pick(
                      "Trợ lý tài chính · 100% số liệu thật & Thẻ xác nhận",
                      "Action Copilot · Grounded Data & HITL Cards"
                    )
                  : pick("Hỏi đáp & hành động nhanh", "Ask & take action")}
              </span>
            </div>
            <p className="text-sm leading-relaxed text-[var(--fg-secondary)]">
              {pick(
                "Hỏi chi tiêu theo tháng, so sánh tháng này với tháng trước, tìm giao dịch, hoặc nhắn trực tiếp để ghi chi tiêu, sửa danh mục và cập nhật mục tiêu tiết kiệm (mọi thay đổi đều có thẻ xác nhận).",
                "Ask about spending, compare months, search transactions, or tell me to log an expense, recategorize a charge, or update your savings target — always with a confirmation card."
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
              const proposalCard = msg.actionProposal ?? resp?.action_proposal ?? null;
              const comparisonDelta = (resp?.data?.comparison_delta ?? null) as {
                current_period?: {
                  label?: string;
                  start_date?: string;
                  end_date?: string;
                  total_net_spending_base?: string;
                };
                baseline_period?: {
                  label?: string;
                  start_date?: string;
                  end_date?: string;
                  total_net_spending_base?: string;
                };
                diff_amount?: string;
                diff_pct?: string | null;
                direction?: string;
              } | null;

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
                  !proposalCard &&
                  resp.tool_name !== "detect_recurring_subscriptions" &&
                  resp.tool_name !== "detect_spending_anomalies" &&
                  resp.tool_name !== "search_transactions" &&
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
                  !proposalCard &&
                  resp.table_columns.length > 0 &&
                  resp.table_rows.length > 0
              );
              const hasSpecializedVisual =
                showSafeToSpend ||
                showMiniBar ||
                showSubscriptions ||
                showAnomalies ||
                Boolean(comparisonDelta) ||
                Boolean(proposalCard);

              const tableExpanded = Boolean(expandedTables[msg.id]);
              const renderTableDirectly = hasTableData && !hasSpecializedVisual;
              const showTableToggle = hasTableData && hasSpecializedVisual;

              return (
                <article
                  key={msg.id}
                  data-testid="analyst-assistant-msg"
                  className="rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-4 space-y-3"
                >
                  <p className="whitespace-pre-line text-sm leading-relaxed text-[var(--fg-primary)]">
                    {msg.text}
                  </p>

                  {msg.error && (
                    <p className="font-mono text-xs text-[var(--accent-warn)]">
                      {msg.error}
                    </p>
                  )}

                  {/* Strict Propose-then-Confirm HITL Action Card */}
                  {proposalCard && (
                    <ActionProposalCard
                      token={token}
                      proposal={proposalCard}
                      baseCurrency={respBaseCcy}
                      onUpdated={(updated) => handleProposalUpdated(msg.id, updated)}
                      onConfirmed={() => void handleProposalConfirmed()}
                      onToast={onToast}
                    />
                  )}

                  {/* Deterministic Period Comparison Strip */}
                  {comparisonDelta?.current_period && comparisonDelta?.baseline_period && (
                    <div
                      data-testid="period-comparison-card"
                      className="rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3 space-y-2"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="micro-label">
                          {pick("SO SÁNH 2 KỲ", "PERIOD COMPARISON")}
                        </span>
                        {comparisonDelta.diff_amount !== undefined && (
                          <span
                            className={cn(
                              "font-mono text-xs font-semibold tabular-nums whitespace-nowrap",
                              toNumeric(comparisonDelta.diff_amount) <= 0
                                ? "text-[var(--accent-safe)]"
                                : "text-[var(--accent-warn)]"
                            )}
                          >
                            {formatMoney(comparisonDelta.diff_amount, respBaseCcy, {
                              signed: true,
                            })}
                            {comparisonDelta.diff_pct ? ` (${comparisonDelta.diff_pct}%)` : ""}
                          </span>
                        )}
                      </div>
                      <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-xs tabular-nums whitespace-nowrap">
                        <span className="text-[var(--fg-muted)]">
                          {comparisonDelta.baseline_period.label}:{" "}
                          {formatMoney(
                            comparisonDelta.baseline_period.total_net_spending_base,
                            respBaseCcy
                          )}
                        </span>
                        <ArrowRight className="h-3 w-3 text-[var(--fg-muted)]" />
                        <span className="font-semibold text-[var(--fg-primary)]">
                          {comparisonDelta.current_period.label}:{" "}
                          {formatMoney(
                            comparisonDelta.current_period.total_net_spending_base,
                            respBaseCcy
                          )}
                        </span>
                      </div>
                    </div>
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

                  {/* Declarative UI Block 5: GroundedTableCard */}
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

            {/* Live streamed text preview bubble */}
            {streaming && streamingText && (
              <article className="rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-4">
                <p className="whitespace-pre-line text-sm leading-relaxed text-[var(--fg-primary)]">
                  {streamingText}
                </p>
              </article>
            )}

            {/* Calm consumer streaming status line */}
            {streaming && !streamingText && !showTelemetry && (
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

        {/* Thumb-friendly Starter Prompt Chips */}
        <div className="relative">
          <div className="flex gap-2 overflow-x-auto pb-1 pr-6 no-scrollbar">
            {starterChips.map((chip) => (
              <button
                key={chip}
                type="button"
                disabled={streaming || transcribing}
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

        {/* Analyst Chat Input Bar with Inline Voice Mic */}
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void sendQuestion(input);
          }}
          className="flex items-center gap-1.5 rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-1.5 pl-4 focus-within:border-[var(--fg-primary)]"
        >
          <Input
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder={
              recording
                ? pick("Đang ghi âm... bấm nút dừng để gửi", "Listening... tap stop to send")
                : transcribing
                  ? pick("Đang chuyển giọng nói...", "Transcribing voice...")
                  : pick(
                      "Hỏi chi tiêu hoặc nhắn để ghi/sửa giao dịch...",
                      "Ask about spending or log/update a transaction..."
                    )
            }
            data-testid="analyst-chat-input"
            disabled={streaming || recording || transcribing}
            className="min-h-[44px] border-0 bg-transparent px-0 py-0 text-sm focus-visible:border-0"
          />

          <button
            type="button"
            disabled={streaming || transcribing}
            onClick={() => void handleToggleVoice()}
            aria-label={
              recording
                ? pick("Dừng ghi âm và gửi", "Stop recording and send")
                : pick("Hỏi bằng giọng nói", "Ask by voice")
            }
            data-testid="analyst-voice-mic-btn"
            className={cn(
              "inline-flex min-h-[44px] min-w-[44px] shrink-0 items-center justify-center rounded-xl border transition-colors disabled:opacity-50",
              recording
                ? "border-[var(--accent-signal)] bg-[var(--accent-signal)]/10 text-[var(--accent-signal)]"
                : "border-transparent text-[var(--fg-secondary)] hover:bg-[var(--bg-subtle)] hover:text-[var(--fg-primary)]"
            )}
          >
            {transcribing ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : recording ? (
              <span className="relative inline-flex items-center justify-center">
                <Square className="h-3.5 w-3.5 fill-current" />
                <span className="absolute -top-2 -right-2 h-2 w-2 rounded-full bg-[var(--accent-signal)] animate-signal-dot" />
              </span>
            ) : (
              <Mic className="h-4 w-4" />
            )}
          </button>

          <Button
            type="submit"
            size="icon"
            disabled={streaming || recording || transcribing || !input.trim()}
            aria-label={pick("Gửi câu hỏi", "Send question")}
            data-testid="analyst-chat-submit"
            className="min-h-[44px] min-w-[44px] shrink-0"
          >
            <ArrowUp className="h-4 w-4" />
          </Button>
        </form>
      </section>

      {/* Auto-Forward Setup */}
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
