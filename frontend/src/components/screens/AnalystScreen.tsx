"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  ArrowLeftRight,
  ArrowRight,
  ArrowUp,
  Camera,
  Check,
  ChevronDown,
  ChevronRight,
  ChevronUp,
  FileSpreadsheet,
  Loader2,
  Lock,
  Mic,
  Plus,
  RotateCcw,
  Sparkles,
  Square,
  Upload,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { ActionProposalCard } from "@/components/analyst/ActionProposalCard";
import { EntityEvidenceStrip } from "@/components/analyst/EntityEvidenceStrip";
import { StatementImportProposalCard } from "@/components/analyst/StatementImportProposalCard";
import { SafeToSpendBlock } from "@/components/analyst/SafeToSpendBlock";
import {
  extractMiniBarItems,
  InlineMiniBarChart,
} from "@/components/analyst/InlineMiniBarChart";
import { SubscriptionRadarCard } from "@/components/analyst/SubscriptionRadarCard";
import { AnomalySignalCard } from "@/components/analyst/AnomalySignalCard";
import { GroundedTableCard } from "@/components/analyst/GroundedTableCard";
import { ExecutionTracePill } from "@/components/analyst/ExecutionTracePill";
import {
  confirmHitlItem,
  getCurrentAgentThread,
  resetAgentThread,
  streamAgentChat,
  streamProposeAgentAttachments,
  transcribeAgentVoice,
} from "@/lib/api";
import {
  convertCurrencyDisplay,
  formatChannelTag,
  formatMoney,
  formatShortDate,
  toNumeric,
} from "@/lib/format";
import { inferQuestionLocale, resolveCategoryLabel, useI18n } from "@/lib/i18n";
import type {
  ActionProposalCardData,
  AgentChatResponse,
  CategoryItem,
  ExcludeEntityPayload,
  HITLFeedbackResult,
  PendingHITLItem,
  SafeToSpendResult,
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
];

const STARTER_CHIPS_EN = [
  "How much is safe to spend today?",
  "Compare my spending this month vs last month",
  "Log my ¥1,200 lunch at Yoshinoya",
  "Do I have any recurring subscriptions?",
];

const DEFAULT_HITL_SUGGESTIONS = ["food_dining", "shopping", "other_expense"];

const INLINE_MD_TOKEN_RE = /(\*\*[^*\n]+?\*\*|`[^`\n]+?`|\*[^*\n]+?\*)/g;

function renderInlineMarkdown(line: string, keyPrefix: string): React.ReactNode[] {
  const parts = line.split(INLINE_MD_TOKEN_RE);
  return parts.map((part, idx) => {
    if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
      return (
        <strong
          key={`${keyPrefix}-b-${idx}`}
          className="font-semibold text-[var(--fg-primary)]"
        >
          {part.slice(2, -2)}
        </strong>
      );
    }
    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
      return (
        <code
          key={`${keyPrefix}-c-${idx}`}
          className="rounded bg-[var(--bg-subtle)] px-1 py-0.5 font-mono text-[12px] text-[var(--fg-primary)]"
        >
          {part.slice(1, -1)}
        </code>
      );
    }
    if (part.startsWith("*") && part.endsWith("*") && part.length > 2) {
      return (
        <em
          key={`${keyPrefix}-i-${idx}`}
          className="italic text-[var(--fg-secondary)]"
        >
          {part.slice(1, -1)}
        </em>
      );
    }
    return <React.Fragment key={`${keyPrefix}-t-${idx}`}>{part}</React.Fragment>;
  });
}

function parseMarkdownTableRow(line: string): string[] {
  const trimmed = line.trim().replace(/^\|/, "").replace(/\|$/, "");
  return trimmed.split("|").map((c) => c.trim());
}

function isMarkdownTableSeparator(line: string): boolean {
  const trimmed = line.trim();
  return /^\|?(\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?$/.test(trimmed);
}

function looksNumericCell(cell: string): boolean {
  const clean = cell.replace(/\*\*/g, "").trim();
  return /^[+-]?([¥￥₫$€£]?\s*\d[\d,.]*%?|\d[\d,.]*\s*(%|円|yên|vnd|đ|ngày|tx|giao dịch))$/i.test(
    clean
  );
}

function FormattedAssistantText({ text }: { text: string }) {
  const lines = text.replace(/\r\n/g, "\n").split("\n");
  const blocks: React.ReactNode[] = [];
  let bulletBuffer: string[] = [];
  let orderedBuffer: string[] = [];
  let tableBuffer: string[] = [];

  const flushBullets = (endIdx: number) => {
    if (bulletBuffer.length === 0) return;
    const items = bulletBuffer;
    bulletBuffer = [];
    blocks.push(
      <ul
        key={`ul-${endIdx}`}
        className="list-disc pl-5 space-y-1 text-sm leading-relaxed text-[var(--fg-primary)]"
      >
        {items.map((item, i) => (
          <li key={`li-${endIdx}-${i}`}>
            {renderInlineMarkdown(item, `li-${endIdx}-${i}`)}
          </li>
        ))}
      </ul>
    );
  };

  const flushOrdered = (endIdx: number) => {
    if (orderedBuffer.length === 0) return;
    const items = orderedBuffer;
    orderedBuffer = [];
    blocks.push(
      <ol
        key={`ol-${endIdx}`}
        className="list-decimal pl-5 space-y-1 text-sm leading-relaxed text-[var(--fg-primary)]"
      >
        {items.map((item, i) => (
          <li key={`oli-${endIdx}-${i}`}>
            {renderInlineMarkdown(item, `oli-${endIdx}-${i}`)}
          </li>
        ))}
      </ol>
    );
  };

  const flushTable = (endIdx: number) => {
    if (tableBuffer.length === 0) return;
    const rawRows = tableBuffer;
    tableBuffer = [];
    const dataRows = rawRows.filter((ln) => !isMarkdownTableSeparator(ln));
    if (dataRows.length < 2) {
      dataRows.forEach((ln, idx) => {
        blocks.push(
          <p
            key={`tp-${endIdx}-${idx}`}
            className="text-sm leading-relaxed text-[var(--fg-primary)]"
          >
            {renderInlineMarkdown(ln, `tp-${endIdx}-${idx}`)}
          </p>
        );
      });
      return;
    }
    const headerCells = parseMarkdownTableRow(dataRows[0]);
    const bodyRows = dataRows.slice(1).map(parseMarkdownTableRow);
    blocks.push(
      <div
        key={`md-tbl-${endIdx}`}
        className="w-full max-w-full overflow-x-auto rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)]"
      >
        <table className="w-full border-collapse text-left text-[12px]">
          <thead>
            <tr className="border-b border-[var(--border-hairline)] bg-[var(--bg-subtle)]/50">
              {headerCells.map((hc, cIdx) => {
                const colIsNum =
                  bodyRows.length > 0 &&
                  bodyRows.every((r) => !r[cIdx] || looksNumericCell(r[cIdx]));
                return (
                  <th
                    key={`th-${endIdx}-${cIdx}`}
                    className={`px-2.5 py-1.5 text-[10px] font-semibold uppercase tracking-[0.05em] text-[var(--fg-muted)] ${
                      colIsNum ? "whitespace-nowrap text-right" : "text-left"
                    }`}
                  >
                    {renderInlineMarkdown(hc, `th-${endIdx}-${cIdx}`)}
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody className="divide-y divide-[var(--border-hairline)] bg-[var(--bg-surface)]">
            {bodyRows.map((cells, rIdx) => (
              <tr key={`tr-${endIdx}-${rIdx}`}>
                {headerCells.map((_, cIdx) => {
                  const val = cells[cIdx] ?? "";
                  const isNum = looksNumericCell(val);
                  return (
                    <td
                      key={`td-${endIdx}-${rIdx}-${cIdx}`}
                      className={`px-2.5 py-1.5 text-[var(--fg-primary)] ${
                        isNum
                          ? "money-num whitespace-nowrap text-right tabular-nums"
                          : "break-words text-left"
                      }`}
                    >
                      {renderInlineMarkdown(val, `td-${endIdx}-${rIdx}-${cIdx}`)}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  };

  const flushAll = (endIdx: number) => {
    flushBullets(endIdx);
    flushOrdered(endIdx);
    flushTable(endIdx);
  };

  lines.forEach((rawLine, idx) => {
    const trimmed = rawLine.trim();

    // Markdown table line (`| a | b |`)
    if (trimmed.startsWith("|") && trimmed.endsWith("|") && trimmed.includes("|")) {
      flushBullets(idx);
      flushOrdered(idx);
      tableBuffer.push(trimmed);
      return;
    }
    flushTable(idx);

    // Horizontal rule (`---`, `***`, `___`)
    if (/^(?:-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      flushAll(idx);
      blocks.push(
        <hr
          key={`hr-${idx}`}
          className="my-2 border-0 border-t border-[var(--border-hairline)]"
        />
      );
      return;
    }

    // Headings (`##`, `###`, `####`)
    const headingMatch = rawLine.match(/^\s*(#{1,4})\s+(.+)$/);
    if (headingMatch) {
      flushAll(idx);
      const level = headingMatch[1].length;
      const cls =
        level <= 2
          ? "pt-1 text-sm font-semibold tracking-tight text-[var(--fg-primary)]"
          : "pt-1 text-[13px] font-semibold text-[var(--fg-primary)]";
      blocks.push(
        <h3 key={`h-${idx}`} className={cls}>
          {renderInlineMarkdown(headingMatch[2], `h-${idx}`)}
        </h3>
      );
      return;
    }

    // Unordered bullets (`- `, `* `, `• `)
    const bulletMatch = rawLine.match(/^\s*[-*•]\s+(.+)$/);
    if (bulletMatch) {
      flushOrdered(idx);
      bulletBuffer.push(bulletMatch[1]);
      return;
    }
    flushBullets(idx);

    // Ordered list (`1. `, `2. `)
    const orderedMatch = rawLine.match(/^\s*\d+[.)]\s+(.+)$/);
    if (orderedMatch) {
      orderedBuffer.push(orderedMatch[1]);
      return;
    }
    flushOrdered(idx);

    if (!trimmed) {
      return;
    }
    blocks.push(
      <p
        key={`p-${idx}`}
        className="text-sm leading-relaxed text-[var(--fg-primary)]"
      >
        {renderInlineMarkdown(rawLine, `p-${idx}`)}
      </p>
    );
  });
  flushAll(lines.length);

  if (blocks.length === 0) return null;
  return <div className="min-w-0 max-w-full space-y-1.5">{blocks}</div>;
}

const isReceiptImageFile = (f: File) =>
  f.type.startsWith("image/") || /\.(jpe?g|png|webp|heic|heif|gif)$/i.test(f.name);

const isStatementFile = (f: File) =>
  /\.(csv|tsv|xlsx|xls|pdf|txt)$/i.test(f.name) ||
  f.type.includes("csv") ||
  f.type.includes("spreadsheetml") ||
  f.type === "application/vnd.ms-excel" ||
  f.type === "application/pdf" ||
  f.type === "text/plain" ||
  f.type === "text/tab-separated-values";

function extractClipboardFiles(dt: DataTransfer | null): File[] {
  if (!dt) return [];
  const collected: File[] = [];
  const seen = new Set<string>();
  const add = (f: File | null) => {
    if (!f) return;
    const key = `${f.name}:${f.size}:${f.type}`;
    if (!seen.has(key)) {
      seen.add(key);
      collected.push(f);
    }
  };
  if (dt.files && dt.files.length > 0) {
    Array.from(dt.files).forEach(add);
  }
  if (dt.items && dt.items.length > 0) {
    Array.from(dt.items).forEach((item) => {
      if (item.kind === "file") {
        add(item.getAsFile());
      }
    });
  }
  return collected;
}

function looksLikePastedStatementText(raw: string): boolean {
  const normalized = raw.replace(/\r\n?/g, "\n").trim();
  if (normalized.length < 40) return false;
  const lines = normalized
    .split("\n")
    .map((l) => l.trim())
    .filter(Boolean);
  if (lines.length < 2) return false;

  const firstLine = lines[0];
  const hasDelimitedHeader =
    (firstLine.includes("\t") && firstLine.split("\t").length >= 3) ||
    (firstLine.includes(",") &&
      firstLine.split(",").length >= 3 &&
      /(date|amount|business|transaction|日付|金額|摘要|お支払|お預り|ngày|số tiền|nội dung)/i.test(
        firstLine
      ));
  if (hasDelimitedHeader) return true;

  const dateMatches =
    normalized.match(
      /(?:\d{4}[年/-]\d{1,2}[月/-]\d{1,2}日?|\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b|\d{1,2}月\d{1,2}日)/g
    ) ?? [];
  const amountMatches =
    normalized.match(
      /(?:\d{1,3}(?:,\d{3})+\s*(?:円|vnd|vnđ|đ|₫)?|\d+\s*円|[¥￥]\s*[\d,]{2,}|\d{1,3}(?:\.\d{3})+\s*(?:vnd|vnđ|đ|₫))/gi
    ) ?? [];

  if (lines.length >= 4 && dateMatches.length >= 2 && amountMatches.length >= 2) {
    return true;
  }
  if (dateMatches.length >= 3 && amountMatches.length >= 3 && normalized.length >= 120) {
    return true;
  }
  return false;
}

interface AnalystScreenProps {
  token: string;
  user: UserProfile;
  isSandbox: boolean;
  baseCurrency: string;
  jpyToVndRate: number;
  safeToSpend: SafeToSpendResult | null;
  categories: CategoryItem[];
  pendingHitl: PendingHITLItem[];
  pendingQuestion: string | null;
  onPendingQuestionConsumed: () => void;
  onJumpToFlow: () => void;
  onHitlConfirmed: (txId: string, res: HITLFeedbackResult) => Promise<void> | void;
  onWorkspaceMutated?: () => Promise<void> | void;
  onToast: (text: string, tone?: "safe" | "neutral" | "warn") => void;
}

export function AnalystScreen({
  token,
  user,
  isSandbox,
  baseCurrency,
  jpyToVndRate,
  safeToSpend,
  categories,
  pendingHitl,
  pendingQuestion,
  onPendingQuestionConsumed,
  onJumpToFlow,
  onHitlConfirmed,
  onWorkspaceMutated,
  onToast,
}: AnalystScreenProps) {
  const { lang, pick } = useI18n();
  // Strict 2-layer separation: Telemetry / TracePill visible ONLY in Sandbox Demo mode
  const showTelemetry = isSandbox;

  const [threadId, setThreadId] = useState<string | null>(null);
  const [loadingThread, setLoadingThread] = useState(true);
  const [resettingThread, setResettingThread] = useState(false);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [uploadingFiles, setUploadingFiles] = useState(false);
  const [uploadProgress, setUploadProgress] = useState<{
    percent: number;
    message: string;
  } | null>(null);
  const [streamingText, setStreamingText] = useState("");
  const [liveStatusMessage, setLiveStatusMessage] = useState<string | null>(null);
  const [activeNodes, setActiveNodes] = useState<string[]>([]);
  const [currentNode, setCurrentNode] = useState<string | null>(null);
  const [streamToolKind, setStreamToolKind] = useState<
    "TYPED_TOOL" | "ACTION_CARD" | "SAFE_SQL" | "TOOL/SQL"
  >("TOOL/SQL");
  const [expandedTables, setExpandedTables] = useState<Record<string, boolean>>({});

  // Unified attachment menu & drag-and-drop + transient in-RAM encrypted PDF unlock
  const [attachMenuOpen, setAttachMenuOpen] = useState(false);
  const [isDragging, setIsDragging] = useState(false);
  const [pendingPasswordFiles, setPendingPasswordFiles] = useState<File[] | null>(null);
  const [pendingPasswordFilename, setPendingPasswordFilename] = useState<string>("");
  const [pdfPasswordInput, setPdfPasswordInput] = useState("");
  const attachMenuRef = useRef<HTMLDivElement | null>(null);
  const receiptInputRef = useRef<HTMLInputElement | null>(null);
  const statementInputRef = useRef<HTMLInputElement | null>(null);

  // Compact HITL Quick-Review Card state (for unconfirmed email transactions)
  const [hitlSelectedSlug, setHitlSelectedSlug] = useState<Record<string, string>>({});
  const [hitlTransferMode, setHitlTransferMode] = useState<Record<string, boolean>>({});
  const [hitlConfirmingId, setHitlConfirmingId] = useState<string | null>(null);

  // Inline voice recording state
  const [recording, setRecording] = useState(false);
  const [transcribing, setTranscribing] = useState(false);
  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const audioChunksRef = useRef<Blob[]>([]);
  const streamRef = useRef<MediaStream | null>(null);

  const endRef = useRef<HTMLDivElement | null>(null);
  const busy = streaming || uploadingFiles || transcribing;

  // Close attach popover on outside click
  useEffect(() => {
    if (!attachMenuOpen) return;
    const handleClickOutside = (ev: MouseEvent) => {
      if (attachMenuRef.current && !attachMenuRef.current.contains(ev.target as Node)) {
        setAttachMenuOpen(false);
      }
    };
    document.addEventListener("mousedown", handleClickOutside);
    return () => document.removeEventListener("mousedown", handleClickOutside);
  }, [attachMenuOpen]);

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
    async (rawQuestion: string, excludeEntity?: ExcludeEntityPayload | null) => {
      const q = rawQuestion.trim();
      if (!q || streaming || uploadingFiles) return;

      const userMsg: ChatMessage = {
        id: `u-${Date.now()}`,
        role: "user",
        text: q,
      };
      setMessages((prev) => [...prev, userMsg]);
      setInput("");
      setStreaming(true);
      setStreamingText("");
      setLiveStatusMessage(null);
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
            if (evt.event === "status") {
              setLiveStatusMessage(evt.message);
            } else if (evt.event === "node") {
              setCurrentNode(evt.node);
              setActiveNodes((prev) =>
                prev.includes(evt.node) ? prev : [...prev, evt.node]
              );
              if (evt.node.includes("safe_sql")) {
                setStreamToolKind("SAFE_SQL");
              } else if (evt.node.includes("propose_action")) {
                setStreamToolKind("ACTION_CARD");
              } else if (evt.node.includes("typed_tools") || evt.node.includes("tool_executor")) {
                setStreamToolKind("TYPED_TOOL");
              }
            } else if (evt.event === "answer_delta") {
              setStreamingText((prev) => prev + evt.delta);
            } else if (evt.event === "final") {
              finalResp = evt.response;
            }
          },
          inferredLocale,
          threadId,
          excludeEntity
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
        setLiveStatusMessage(null);
        setCurrentNode(null);
      }
    },
    [lang, pick, showTelemetry, streaming, uploadingFiles, threadId, token]
  );

  const handleAttachmentUpload = useCallback(
    async (files: File[], kindHint: "receipt" | "statement", pdfPassword?: string) => {
      if (files.length === 0 || streaming || uploadingFiles) return;
      setAttachMenuOpen(false);

      if (kindHint === "receipt" && files.length > 1) {
        onToast(
          pick(
            "Chỉ chọn 1 ảnh hóa đơn / chuyển khoản mỗi lượt nhé.",
            "Please select 1 receipt or transfer photo at a time."
          ),
          "warn"
        );
        return;
      }
      if (kindHint === "statement" && files.length > 3) {
        onToast(
          pick(
            "Chỉ hỗ trợ tối đa 3 tệp sao kê CSV/Excel/PDF mỗi lượt.",
            "Up to 3 CSV/Excel/PDF files at a time."
          ),
          "warn"
        );
        return;
      }

      const caption = pdfPassword ? "" : input.trim();
      const namesLabel = files.map((f) => f.name).join(", ");
      const bubblePrefix =
        kindHint === "receipt"
          ? pick(`[Hóa đơn: ${namesLabel}]`, `[Receipt: ${namesLabel}]`)
          : pick(`[Sao kê: ${namesLabel}]`, `[Statement: ${namesLabel}]`);

      if (!pdfPassword) {
        setMessages((prev) => [
          ...prev,
          {
            id: `u-att-${Date.now()}`,
            role: "user",
            text: caption ? `${bubblePrefix} ${caption}` : bubblePrefix,
          },
        ]);
        setInput("");
      }
      setUploadingFiles(true);
      setUploadProgress({
        percent: 8,
        message: pick("Đang đọc hóa đơn / sao kê...", "Reading your attachment..."),
      });

      try {
        const resp = await streamProposeAgentAttachments(
          token,
          {
            files,
            threadId,
            caption: caption || undefined,
            locale: lang,
            pdfPassword,
          },
          (evt) => {
            if (evt.event === "progress") {
              setUploadProgress({
                percent: Math.max(5, Math.min(99, evt.percent)),
                message: evt.message,
              });
            }
          }
        );
        if (resp.thread_id) {
          setThreadId(resp.thread_id);
        }
        const needsPass = Boolean(
          resp.data && (resp.data as Record<string, unknown>).requires_pdf_password
        );
        if (needsPass) {
          // Retain File object ONLY transiently in browser RAM while user enters PDF password
          setPendingPasswordFiles(files);
          setPendingPasswordFilename(
            String((resp.data as Record<string, unknown>).filename || namesLabel)
          );
          setPdfPasswordInput("");
        } else {
          setPendingPasswordFiles(null);
          setPendingPasswordFilename("");
          setPdfPasswordInput("");
        }
        setMessages((prev) => [
          ...prev,
          {
            id: `a-att-${Date.now()}`,
            role: "assistant",
            text: resp.answer,
            response: resp,
            actionProposal: resp.action_proposal ?? null,
          },
        ]);
      } catch (err) {
        const msg =
          err instanceof Error
            ? err.message
            : pick("Không thể đọc tệp đính kèm lúc này.", "Could not process the attachment.");
        setMessages((prev) => [
          ...prev,
          {
            id: `e-att-${Date.now()}`,
            role: "assistant",
            text: msg,
          },
        ]);
        onToast(msg, "warn");
      } finally {
        setUploadingFiles(false);
        setUploadProgress(null);
      }
    },
    [input, lang, onToast, pick, streaming, threadId, token, uploadingFiles]
  );

  const routeIncomingFiles = useCallback(
    (incoming: File[]) => {
      if (incoming.length === 0 || busy) return;
      if (incoming.every(isReceiptImageFile)) {
        void handleAttachmentUpload(incoming.slice(0, 1), "receipt");
      } else if (incoming.every(isStatementFile)) {
        void handleAttachmentUpload(incoming.slice(0, 3), "statement");
      } else {
        onToast(
          pick(
            "Hỗ trợ 1 ảnh hóa đơn hoặc 1–3 tệp sao kê CSV/Excel/PDF.",
            "Supports 1 receipt image or 1–3 CSV/Excel/PDF statements."
          ),
          "warn"
        );
      }
    },
    [busy, handleAttachmentUpload, onToast, pick]
  );

  const handleDropFiles = (e: React.DragEvent) => {
    e.preventDefault();
    e.stopPropagation();
    setIsDragging(false);
    if (busy) return;
    routeIncomingFiles(Array.from(e.dataTransfer.files || []));
  };

  const handleClipboardPaste = useCallback(
    (dt: DataTransfer | null, preventDefault: () => void) => {
      if (!dt || busy || recording) return;
      const pastedFiles = extractClipboardFiles(dt);
      if (pastedFiles.length > 0) {
        preventDefault();
        routeIncomingFiles(pastedFiles);
        return;
      }
      const pastedText = dt.getData("text/plain") || "";
      if (looksLikePastedStatementText(pastedText)) {
        preventDefault();
        const file = new File([pastedText], "pasted_statement.txt", {
          type: "text/plain",
        });
        void handleAttachmentUpload([file], "statement");
      }
    },
    [busy, handleAttachmentUpload, recording, routeIncomingFiles]
  );

  // Allow Cmd+V / Ctrl+V pasting files or copied statements anywhere on the AI chat screen
  useEffect(() => {
    const onWindowPaste = (ev: ClipboardEvent) => {
      const target = ev.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.isContentEditable)
      ) {
        return;
      }
      handleClipboardPaste(ev.clipboardData, () => ev.preventDefault());
    };
    window.addEventListener("paste", onWindowPaste);
    return () => window.removeEventListener("paste", onWindowPaste);
  }, [handleClipboardPaste]);

  const handleResetThread = async () => {
    if (busy || resettingThread) return;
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
    if (streaming || uploadingFiles || transcribing) return;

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

  const handleConfirmHitlQuick = async (item: PendingHITLItem) => {
    setHitlConfirmingId(item.id);
    const isTransfer = Boolean(hitlTransferMode[item.id]);
    const chosenSlug =
      hitlSelectedSlug[item.id] ?? item.category_slug ?? DEFAULT_HITL_SUGGESTIONS[0];

    try {
      const res = await confirmHitlItem(token, item.id, {
        category_slug: isTransfer ? "internal_transfer" : chosenSlug,
        tx_type: isTransfer ? "transfer" : item.tx_type,
      });
      await onHitlConfirmed(item.id, res);
    } catch (err) {
      onToast(
        err instanceof Error
          ? err.message
          : pick("Xác nhận thất bại", "Confirmation failed"),
        "warn"
      );
    } finally {
      setHitlConfirmingId(null);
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
  }, [messages.length, streaming, streamingText, uploadingFiles]);

  const routerDone = activeNodes.some((n) => n.includes("router"));
  const middleDone = activeNodes.some(
    (n) =>
      n.includes("typed_tools") ||
      n.includes("safe_sql") ||
      n.includes("propose_action")
  );
  const synthDone = activeNodes.some((n) => n.includes("synthesizer"));

  const starterChips = lang === "vi" ? STARTER_CHIPS_VI : STARTER_CHIPS_EN;

  const calmStatusText = uploadingFiles
    ? (uploadProgress?.message ||
      pick("Đang đọc hóa đơn / sao kê...", "Reading your attachment..."))
    : liveStatusMessage
      ? liveStatusMessage
      : currentNode === "propose_action_node"
        ? pick("Đang chuẩn bị thẻ xác nhận...", "Preparing confirmation card...")
        : currentNode === "synthesizer_node" || currentNode === "guard_and_finalize_node"
          ? pick("Đang tổng hợp kết quả...", "Putting your summary together...")
          : pick("Đang kiểm tra sổ chi tiêu...", "Checking your spending...");

  const stsDaily = toNumeric(safeToSpend?.safe_to_spend_daily);
  const stsTotal = toNumeric(safeToSpend?.safe_to_spend_total);
  const daysLeft = safeToSpend?.days_remaining;
  const stsIsTight = safeToSpend !== null && stsTotal <= 0;

  const activeHitlItem = pendingHitl[0] ?? null;

  return (
    <div
      onDragOver={(e) => {
        e.preventDefault();
        if (!isDragging) setIsDragging(true);
      }}
      onDragLeave={(e) => {
        if (e.currentTarget === e.target) setIsDragging(false);
      }}
      onDrop={handleDropFiles}
      className="relative space-y-4"
    >
      {/* Hidden native inputs for unified '+' composer */}
      <input
        ref={receiptInputRef}
        type="file"
        accept="image/*"
        data-testid="analyst-receipt-input"
        className="hidden"
        onChange={(e) => {
          const pickedFiles = Array.from(e.target.files || []);
          if (pickedFiles.length > 0) {
            void handleAttachmentUpload(pickedFiles.slice(0, 1), "receipt");
          }
          e.target.value = "";
        }}
      />
      <input
        ref={statementInputRef}
        type="file"
        accept=".csv,.tsv,.xlsx,.xls,.pdf,text/csv,application/pdf,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,application/vnd.ms-excel"
        multiple
        data-testid="analyst-statement-input"
        className="hidden"
        onChange={(e) => {
          const pickedFiles = Array.from(e.target.files || []);
          if (pickedFiles.length > 0) {
            void handleAttachmentUpload(pickedFiles.slice(0, 3), "statement");
          }
          e.target.value = "";
        }}
      />

      {/* Desktop Drag-and-Drop Overlay */}
      {isDragging && (
        <div
          data-testid="analyst-drop-overlay"
          onDragLeave={() => setIsDragging(false)}
          className="fixed inset-0 z-40 flex items-center justify-center bg-[var(--bg-canvas)]/85 backdrop-blur-xs p-6"
        >
          <div className="flex max-w-sm flex-col items-center gap-3 rounded-[20px] border-2 border-dashed border-[var(--fg-primary)] bg-[var(--bg-surface)] px-8 py-10 text-center">
            <Upload className="h-7 w-7 text-[var(--fg-primary)]" />
            <p className="text-sm font-semibold text-[var(--fg-primary)]">
              {pick("Thả tệp vào đây để Trợ lí AI đọc", "Drop files for AI Copilot")}
            </p>
            <p className="text-xs text-[var(--fg-secondary)]">
              {pick(
                "1 ảnh hóa đơn / chuyển khoản, hoặc 1–3 tệp sao kê CSV / PDF",
                "1 receipt photo, or 1–3 CSV / PDF statements"
              )}
            </p>
          </div>
        </div>
      )}

      {/* 1-Line Safe-to-Spend Status Strip + New Chat */}
      <section className="space-y-2">
        <div className="flex items-center justify-between gap-2">
          <button
            type="button"
            onClick={onJumpToFlow}
            data-testid="analyst-sts-pill"
            className="flex min-h-[44px] min-w-0 flex-1 items-center justify-between gap-2 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3.5 text-left transition-colors hover:border-[var(--border-strong)]"
          >
            <span className="flex min-w-0 items-center gap-2">
              <span
                className={cn(
                  "h-2 w-2 shrink-0 rounded-full",
                  stsIsTight ? "bg-[var(--accent-warn)]" : "bg-[var(--accent-safe)]"
                )}
              />
              <span className="truncate text-xs text-[var(--fg-secondary)]">
                {pick("Hôm nay có thể tiêu:", "Safe today:")}{" "}
                <span className="money-num font-semibold text-[var(--fg-primary)]">
                  {formatMoney(stsDaily, baseCurrency)}
                </span>
                {daysLeft !== undefined && (
                  <span className="text-[var(--fg-muted)]">
                    {" "}
                    · {pick(`Còn ${daysLeft} ngày`, `${daysLeft}d left`)}
                  </span>
                )}
              </span>
            </span>
            <ChevronRight className="h-3.5 w-3.5 shrink-0 text-[var(--fg-muted)]" />
          </button>

          <button
            type="button"
            disabled={busy || resettingThread}
            onClick={() => void handleResetThread()}
            data-testid="analyst-new-chat-btn"
            aria-label={pick("Cuộc trò chuyện mới", "New chat")}
            title={pick("Cuộc trò chuyện mới", "New chat")}
            className="inline-flex min-h-[44px] min-w-[44px] shrink-0 items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-secondary)] transition-colors hover:border-[var(--border-strong)] hover:text-[var(--fg-primary)] disabled:opacity-50"
          >
            {resettingThread ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <RotateCcw className="h-4 w-4" />
            )}
          </button>
        </div>

        {/* Technical SSE Node Pipeline Strip — STRICTLY Sandbox Demo Mode Only */}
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

      {/* Compact 1-Tap HITL Review Card (ONLY visible when pending email/uncertain tx exists) */}
      {activeHitlItem && (() => {
        const rawSuggested = Array.isArray(
          activeHitlItem.metadata_json?.suggested_categories
        )
          ? (activeHitlItem.metadata_json.suggested_categories as string[])
          : [];
        const pillSlugs = Array.from(
          new Set(
            [
              ...(rawSuggested.length > 0 ? rawSuggested : DEFAULT_HITL_SUGGESTIONS),
              activeHitlItem.category_slug || "other_expense",
            ].filter(Boolean)
          )
        ).slice(0, 3);
        const activeSlug =
          hitlSelectedSlug[activeHitlItem.id] ??
          activeHitlItem.category_slug ??
          pillSlugs[0];
        const isTransfer = Boolean(hitlTransferMode[activeHitlItem.id]);
        const showConv =
          activeHitlItem.currency_original.toUpperCase() !== baseCurrency.toUpperCase();
        const convVal = showConv
          ? convertCurrencyDisplay(
              activeHitlItem.amount_original,
              activeHitlItem.currency_original,
              baseCurrency,
              jpyToVndRate
            )
          : 0;

        return (
          <section
            data-testid="analyst-hitl-card"
            aria-label={pick("Duyệt nhanh giao dịch", "Quick transaction review")}
            className="rounded-[16px] border border-[var(--accent-warn)]/40 bg-[var(--bg-surface)] p-3.5 space-y-2.5"
          >
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-1.5">
                <span className="h-2 w-2 rounded-full bg-[var(--accent-warn)]" />
                <span className="text-[11px] font-mono font-semibold uppercase tracking-[0.1em] text-[var(--fg-primary)]">
                  {pick("XÁC NHẬN NHANH", "QUICK CONFIRM")}
                </span>
              </div>
              <Badge variant="warn">
                {pendingHitl.length > 1
                  ? `1 / ${pendingHitl.length}`
                  : formatChannelTag(activeHitlItem.source_channel, lang)}
              </Badge>
            </div>

            <div className="flex items-baseline justify-between gap-3">
              <div className="min-w-0">
                <p className="truncate text-sm font-semibold text-[var(--fg-primary)]">
                  {activeHitlItem.merchant_normalized || activeHitlItem.merchant_raw_sanitized}
                </p>
                <p className="mt-0.5 font-mono text-[11px] text-[var(--fg-muted)]">
                  {formatShortDate(activeHitlItem.occurred_at, user.timezone, lang)}
                </p>
              </div>
              <div className="shrink-0 text-right">
                <p className="money-num text-sm font-semibold text-[var(--fg-primary)]">
                  {formatMoney(activeHitlItem.amount_original, activeHitlItem.currency_original)}
                </p>
                {showConv && (
                  <p className="money-num text-[11px] text-[var(--fg-muted)]">
                    ≈ {formatMoney(convVal, baseCurrency)}
                  </p>
                )}
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-1.5">
              {pillSlugs.map((slug) => {
                const selected = !isTransfer && activeSlug === slug;
                return (
                  <button
                    key={slug}
                    type="button"
                    onClick={() => {
                      setHitlTransferMode((prev) => ({
                        ...prev,
                        [activeHitlItem.id]: false,
                      }));
                      setHitlSelectedSlug((prev) => ({
                        ...prev,
                        [activeHitlItem.id]: slug,
                      }));
                    }}
                    className={cn(
                      "min-h-[44px] rounded-full border px-3 text-xs font-medium transition-colors",
                      selected
                        ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                        : "border-[var(--border-hairline)] bg-[var(--bg-elevated)] text-[var(--fg-secondary)] hover:border-[var(--border-strong)]"
                    )}
                  >
                    {resolveCategoryLabel(slug, lang, categories)}
                  </button>
                );
              })}

              <button
                type="button"
                onClick={() =>
                  setHitlTransferMode((prev) => ({
                    ...prev,
                    [activeHitlItem.id]: !prev[activeHitlItem.id],
                  }))
                }
                className={cn(
                  "inline-flex min-h-[44px] items-center gap-1 rounded-full border px-3 text-xs font-medium transition-colors",
                  isTransfer
                    ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                    : "border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-secondary)]"
                )}
              >
                <ArrowLeftRight className="h-3.5 w-3.5" />
                {pick("Chuyển khoản", "Transfer")}
              </button>

              <Button
                type="button"
                size="sm"
                disabled={hitlConfirmingId === activeHitlItem.id}
                onClick={() => void handleConfirmHitlQuick(activeHitlItem)}
                data-testid="hitl-confirm-btn"
                className="ml-auto min-h-[44px] px-4 text-xs font-semibold"
              >
                <Check className="h-3.5 w-3.5" />
                {hitlConfirmingId === activeHitlItem.id
                  ? pick("Đang lưu...", "Saving...")
                  : pick("Xác nhận", "Confirm")}
              </Button>
            </div>
          </section>
        );
      })()}

      {/* Conversation Stream */}
      <section
        aria-label={pick("Hội thoại Trợ lí AI", "Copilot Conversation")}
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
                {pick("Hỏi, ghi chi tiêu & nạp sao kê ngay tại đây", "Ask, log expenses & import statements")}
              </span>
            </div>
            <p className="text-sm leading-relaxed text-[var(--fg-secondary)]">
              {pick(
                "Nhắn tự nhiên, bấm micro để nói, dán trực tiếp (⌘V / Ctrl+V) hoặc bấm dấu + để gửi ảnh hóa đơn hay sao kê CSV/PDF. Mọi thay đổi sổ luôn hiện thẻ xác nhận trước khi lưu.",
                "Type naturally, tap the mic, paste (⌘V / Ctrl+V), or press + for a receipt photo or CSV/PDF statement. Every ledger change asks your confirmation first."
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
                  <FormattedAssistantText text={msg.text} />

                  {msg.error && (
                    <p className="font-mono text-xs text-[var(--accent-warn)]">
                      {msg.error}
                    </p>
                  )}

                  {/* Consumer-Calm Collapsible "Nguồn tổng hợp" + 1-Tap Exclude */}
                  {resp?.entity_evidence && resp.entity_evidence.length > 0 && (
                    <EntityEvidenceStrip
                      groups={resp.entity_evidence}
                      disabled={busy}
                      onExcludeSource={(excl) => {
                        const prompt = pick(
                          `Tách "${excl.merchant_raw}" khỏi nhóm "${excl.exclude_from_brand}" giúp mình nhé.`,
                          `Exclude "${excl.merchant_raw}" from "${excl.exclude_from_brand}".`
                        );
                        void sendQuestion(prompt, excl);
                      }}
                      onSuggestMissing={(clusterLabel) => {
                        setInput(
                          pick(
                            `Cộng thêm tên sao kê khác vào nhóm ${clusterLabel}: `,
                            `Also include another statement name in ${clusterLabel}: `
                          )
                        );
                      }}
                    />
                  )}

                  {/* Unified Propose-then-Confirm Cards */}
                  {proposalCard?.action_type === "import_statement" ? (
                    <StatementImportProposalCard
                      token={token}
                      proposal={proposalCard}
                      baseCurrency={respBaseCcy}
                      categories={categories}
                      isSandbox={isSandbox}
                      onUpdated={(updated) => handleProposalUpdated(msg.id, updated)}
                      onConfirmed={() => void handleProposalConfirmed()}
                      onToast={onToast}
                    />
                  ) : proposalCard ? (
                    <ActionProposalCard
                      token={token}
                      proposal={proposalCard}
                      baseCurrency={respBaseCcy}
                      onUpdated={(updated) => handleProposalUpdated(msg.id, updated)}
                      onConfirmed={() => void handleProposalConfirmed()}
                      onToast={onToast}
                    />
                  ) : null}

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

                  {resp && showSafeToSpend && (
                    <SafeToSpendBlock
                      data={resp.data}
                      baseCurrency={respBaseCcy}
                      showTelemetry={showTelemetry}
                    />
                  )}

                  {resp && showMiniBar && (
                    <InlineMiniBarChart
                      items={miniBarItems}
                      title={pick("PHÂN BỔ CHI TIÊU", "SPENDING BREAKDOWN")}
                    />
                  )}

                  {resp && showSubscriptions && (
                    <SubscriptionRadarCard
                      data={resp.data}
                      baseCurrency={respBaseCcy}
                    />
                  )}

                  {resp && showAnomalies && (
                    <AnomalySignalCard
                      data={resp.data}
                      baseCurrency={respBaseCcy}
                      categories={categories}
                    />
                  )}

                  {resp && renderTableDirectly && (
                    <GroundedTableCard
                      columns={resp.table_columns}
                      rows={resp.table_rows}
                      schema={resp.table_schema}
                      baseCurrency={respBaseCcy}
                      timezone={user.timezone}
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
                          schema={resp.table_schema}
                          baseCurrency={respBaseCcy}
                          timezone={user.timezone}
                          categories={categories}
                        />
                      )}
                    </div>
                  )}

                  {/* ExecutionTracePill — STRICTLY Sandbox Demo Mode Only */}
                  {resp && showTelemetry && <ExecutionTracePill response={resp} />}
                </article>
              );
            })}

            {streaming && streamingText && (
              <article className="rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-4">
                <FormattedAssistantText text={streamingText} />
              </article>
            )}

            {(streaming || uploadingFiles) && !streamingText && (
              <div
                data-testid="analyst-calm-status"
                className="inline-flex max-w-full flex-col gap-1.5 rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3.5 py-2 text-xs text-[var(--fg-secondary)]"
              >
                <div className="inline-flex items-center gap-2">
                  <span className="h-2 w-2 shrink-0 rounded-full bg-[var(--accent-safe)] animate-signal-dot" />
                  <span>{calmStatusText}</span>
                  {uploadingFiles && uploadProgress && (
                    <span className="money-num ml-1 text-[11px] text-[var(--fg-muted)]">
                      {uploadProgress.percent}%
                    </span>
                  )}
                </div>
                {uploadingFiles && uploadProgress && (
                  <div
                    data-testid="analyst-upload-progress-bar"
                    className="h-1 w-48 overflow-hidden rounded-full bg-[var(--bg-subtle)]"
                  >
                    <div
                      className="h-full rounded-full bg-[var(--accent-safe)] transition-all duration-300"
                      style={{ width: `${uploadProgress.percent}%` }}
                    />
                  </div>
                )}
              </div>
            )}

            <div ref={endRef} className="scroll-mb-28" />
          </div>
        )}

        {/* Thumb-friendly Starter Prompt Chips (shown when chat is fresh) */}
        {messages.length === 0 && (
          <div className="relative">
            <div className="flex gap-2 overflow-x-auto pb-1 pr-6 no-scrollbar">
              {starterChips.map((chip) => (
                <button
                  key={chip}
                  type="button"
                  disabled={busy}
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
        )}

        {/* In-RAM Encrypted PDF Password Prompt (never persisted on server) */}
        {pendingPasswordFiles && pendingPasswordFiles.length > 0 && (
          <form
            data-testid="pdf-password-unlock-form"
            onSubmit={(e) => {
              e.preventDefault();
              if (!pdfPasswordInput.trim() || busy) return;
              const filesToUnlock = pendingPasswordFiles;
              const pass = pdfPasswordInput;
              setPdfPasswordInput("");
              void handleAttachmentUpload(filesToUnlock, "statement", pass);
            }}
            className="flex flex-wrap items-center gap-2 rounded-[14px] border border-[var(--border-strong)] bg-[var(--bg-elevated)] p-3"
          >
            <div className="flex min-w-0 flex-1 items-center gap-2">
              <Lock className="h-4 w-4 shrink-0 text-[var(--accent-warn)]" />
              <div className="min-w-0">
                <p className="truncate text-xs font-semibold text-[var(--fg-primary)]">
                  {pick(
                    `Mở khóa PDF: ${pendingPasswordFilename}`,
                    `Unlock PDF: ${pendingPasswordFilename}`
                  )}
                </p>
                <p className="text-[11px] text-[var(--fg-muted)]">
                  {pick(
                    "Chỉ giải mã tạm trong RAM, không lưu mật khẩu.",
                    "Decrypted in RAM only — password is never stored."
                  )}
                </p>
              </div>
            </div>
            <div className="flex w-full items-center gap-2 sm:w-auto">
              <Input
                type="password"
                value={pdfPasswordInput}
                onChange={(e) => setPdfPasswordInput(e.target.value)}
                placeholder={pick("Nhập mật khẩu PDF...", "Enter PDF password...")}
                data-testid="pdf-password-input"
                disabled={busy}
                className="min-h-[44px] flex-1 sm:w-48"
              />
              <Button
                type="submit"
                disabled={busy || !pdfPasswordInput.trim()}
                data-testid="pdf-password-submit"
                className="min-h-[44px] text-xs font-semibold"
              >
                {uploadingFiles ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : pick("Mở đọc", "Unlock")}
              </Button>
              <Button
                type="button"
                variant="outline"
                disabled={busy}
                onClick={() => {
                  setPendingPasswordFiles(null);
                  setPendingPasswordFilename("");
                  setPdfPasswordInput("");
                }}
                className="min-h-[44px] text-xs"
              >
                {pick("Hủy", "Cancel")}
              </Button>
            </div>
          </form>
        )}

        {/* Unified Multimodal Composer: '+' (1 Receipt OR 1-3 CSV/Excel/PDF) + Text + Voice + Send */}
        <div ref={attachMenuRef} className="relative">
          {attachMenuOpen && (
            <div
              data-testid="analyst-attach-menu"
              role="menu"
              className="absolute bottom-full left-0 z-30 mb-2 w-72 overflow-hidden rounded-[16px] border border-[var(--border-strong)] bg-[var(--bg-surface)] divide-y divide-[var(--border-hairline)]"
            >
              <button
                type="button"
                role="menuitem"
                data-testid="attach-receipt-option"
                onClick={() => {
                  setAttachMenuOpen(false);
                  receiptInputRef.current?.click();
                }}
                className="flex min-h-[52px] w-full items-center gap-3 px-4 py-3 text-left transition-colors hover:bg-[var(--bg-elevated)]"
              >
                <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-elevated)]">
                  <Camera className="h-4 w-4 text-[var(--fg-primary)]" />
                </span>
                <div className="min-w-0">
                  <p className="text-xs font-semibold text-[var(--fg-primary)]">
                    {pick("Ảnh hóa đơn / chuyển khoản", "Receipt / Transfer photo")}
                  </p>
                  <p className="text-[11px] text-[var(--fg-muted)]">
                    {pick("1 ảnh = 1 giao dịch · Hỏi xác nhận trước", "1 photo = 1 tx · Confirm before saving")}
                  </p>
                </div>
              </button>

              <button
                type="button"
                role="menuitem"
                data-testid="attach-statement-option"
                onClick={() => {
                  setAttachMenuOpen(false);
                  statementInputRef.current?.click();
                }}
                className="flex min-h-[52px] w-full items-center gap-3 px-4 py-3 text-left transition-colors hover:bg-[var(--bg-elevated)]"
              >
                <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-elevated)]">
                  <FileSpreadsheet className="h-4 w-4 text-[var(--fg-primary)]" />
                </span>
                <div className="min-w-0">
                  <p className="text-xs font-semibold text-[var(--fg-primary)]">
                    {pick("Sao kê CSV / Excel / PDF (tối đa 3 tệp)", "CSV / Excel / PDF statement (up to 3)")}
                  </p>
                  <p className="text-[11px] text-[var(--fg-muted)]">
                    {pick("PayPay · MUFG · VCB · TCB · Tự lọc nạp ví", "PayPay · MUFG · VCB · TCB · Auto-filters top-ups")}
                  </p>
                </div>
              </button>
            </div>
          )}

          <form
            onSubmit={(e) => {
              e.preventDefault();
              void sendQuestion(input);
            }}
            className="flex items-center gap-1 rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-1.5 focus-within:border-[var(--fg-primary)]"
          >
            {/* Unified '+' Attachment Trigger */}
            <button
              type="button"
              disabled={busy || recording}
              onClick={() => setAttachMenuOpen((prev) => !prev)}
              aria-expanded={attachMenuOpen}
              aria-label={pick("Đính kèm ảnh hóa đơn hoặc sao kê CSV/PDF", "Attach receipt or CSV/PDF statement")}
              data-testid="analyst-attach-btn"
              className={cn(
                "inline-flex min-h-[44px] min-w-[44px] shrink-0 items-center justify-center rounded-xl border transition-colors disabled:opacity-50",
                attachMenuOpen
                  ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                  : "border-transparent text-[var(--fg-secondary)] hover:bg-[var(--bg-subtle)] hover:text-[var(--fg-primary)]"
              )}
            >
              {uploadingFiles ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Plus className="h-4 w-4" />
              )}
            </button>

            <Input
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onPaste={(e) => handleClipboardPaste(e.clipboardData, () => e.preventDefault())}
              placeholder={
                recording
                  ? pick("Đang ghi âm... bấm dừng để gửi", "Listening... tap stop to send")
                  : transcribing
                    ? pick("Đang chuyển giọng nói...", "Transcribing voice...")
                    : uploadingFiles
                      ? pick("Đang phân tích tệp đính kèm...", "Analyzing attachment...")
                      : pick(
                          "Hỏi chi tiêu, ghi khoản chi, hoặc dán / bấm + gửi sao kê...",
                          "Ask, log an expense, or paste / tap + for CSV & PDF..."
                        )
              }
              data-testid="analyst-chat-input"
              disabled={busy || recording}
              className="min-h-[44px] border-0 bg-transparent px-1.5 py-0 text-sm focus-visible:border-0"
            />

            <button
              type="button"
              disabled={streaming || uploadingFiles || transcribing}
              onClick={() => void handleToggleVoice()}
              aria-label={
                recording
                  ? pick("Dừng ghi âm và gửi", "Stop recording and send")
                  : pick("Nói bằng giọng nói", "Speak by voice")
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
              disabled={busy || recording || !input.trim()}
              aria-label={pick("Gửi", "Send")}
              data-testid="analyst-chat-submit"
              className="min-h-[44px] min-w-[44px] shrink-0"
            >
              <ArrowUp className="h-4 w-4" />
            </Button>
          </form>
        </div>
      </section>
    </div>
  );
}
