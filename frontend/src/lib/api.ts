import type {
  AccountItem,
  ActionConfirmResponse,
  ActionProposalCardData,
  AgentChatResponse,
  AgentStreamEvent,
  AgentThreadResponse,
  AttachmentStreamEvent,
  AuthTokenResponse,
  BudgetMode,
  CategoryItem,
  CommitOnboardingAgentPayload,
  DriftSimulationResponse,
  ExcludeEntityPayload,
  FxQuote,
  HITLFeedbackResult,
  ImportStagedResponse,
  IngestResult,
  InjectionSimulationResponse,
  ObligationItem,
  OnboardingAgentTurnResponse,
  OnboardingResponse,
  ParseErrorReportResponse,
  PendingHITLItem,
  ProactiveAlertItem,
  ReconciliationResult,
  RedactionPreviewResponse,
  SafeToSpendResult,
  SandboxStartResponse,
  SandboxTelemetryResponse,
  SourceChannel,
  SpendingBreakdownResult,
  TransactionItem,
  TxType,
  UserProfile,
} from "./types";

const API_BASE =
  typeof window !== "undefined"
    ? process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000"
    : process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

export class ApiError extends Error {
  status: number;
  code?: string;
  constructor(message: string, status: number, code?: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

async function requestJson<T>(
  path: string,
  options: {
    method?: string;
    token?: string | null;
    body?: unknown;
    formData?: FormData;
  } = {}
): Promise<T> {
  const headers: Record<string, string> = {};
  if (options.token) {
    headers["Authorization"] = `Bearer ${options.token}`;
  }
  let fetchBody: BodyInit | undefined;
  if (options.formData) {
    fetchBody = options.formData;
  } else if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
    fetchBody = JSON.stringify(options.body);
  }

  const res = await fetch(`${API_BASE}${path}`, {
    method: options.method ?? "GET",
    headers,
    body: fetchBody,
  });

  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    let code: string | undefined;
    try {
      const errJson = (await res.json()) as {
        detail?: string | { message?: string; code?: string };
        code?: string;
      };
      if (typeof errJson?.code === "string") {
        code = errJson.code;
      }
      if (typeof errJson?.detail === "string") {
        detail = errJson.detail;
      } else if (errJson?.detail && typeof errJson.detail === "object") {
        if (errJson.detail.message) detail = String(errJson.detail.message);
        if (errJson.detail.code) code = String(errJson.detail.code);
      }
    } catch {
      // ignore parse failure
    }
    throw new ApiError(detail, res.status, code);
  }

  if (res.status === 204) {
    return undefined as unknown as T;
  }
  return (await res.json()) as T;
}

// ---------------------------------------------------------------------------
// Auth & Sandbox
// ---------------------------------------------------------------------------

export function startSandbox(): Promise<SandboxStartResponse> {
  return requestJson<SandboxStartResponse>("/api/v1/sandbox/start", {
    method: "POST",
  });
}

export function startGuestSession(): Promise<AuthTokenResponse> {
  return requestJson<AuthTokenResponse>("/api/v1/auth/guest", {
    method: "POST",
  });
}

export function claimGuestEmail(
  token: string,
  email: string
): Promise<AuthTokenResponse> {
  return requestJson<AuthTokenResponse>("/api/v1/auth/claim-email", {
    method: "POST",
    token,
    body: { email },
  });
}

export function importStagedFromGuest(
  token: string,
  payload: { session_id?: string; analysis_id?: string; guest_token: string }
): Promise<ImportStagedResponse> {
  return requestJson<ImportStagedResponse>("/api/v1/auth/import-staged-from-guest", {
    method: "POST",
    token,
    body: payload,
  });
}

export function startOnboardingAgent(
  token: string,
  payload: { lang?: "vi" | "en"; resume?: boolean } = {}
): Promise<OnboardingAgentTurnResponse> {
  return requestJson<OnboardingAgentTurnResponse>("/api/v1/onboarding/agent/start", {
    method: "POST",
    token,
    body: {
      lang: payload.lang ?? "vi",
      resume: payload.resume ?? true,
    },
  });
}

export function submitOnboardingAgentTurn(
  token: string,
  payload: {
    session_id: string;
    selected_options?: string[];
    free_text?: string;
    audio?: Blob | null;
    audioFilename?: string;
    files?: File[];
    skip?: boolean;
    lang?: "vi" | "en";
  }
): Promise<OnboardingAgentTurnResponse> {
  const fd = new FormData();
  fd.append("session_id", payload.session_id);
  if (payload.selected_options && payload.selected_options.length > 0) {
    fd.append("selected_options_json", JSON.stringify(payload.selected_options));
  }
  if (payload.free_text && payload.free_text.trim()) {
    fd.append("free_text", payload.free_text.trim());
  }
  if (payload.audio) {
    fd.append("audio", payload.audio, payload.audioFilename ?? "onboarding-voice.webm");
  }
  if (payload.files && payload.files.length > 0) {
    for (const file of payload.files.slice(0, 3)) {
      fd.append("files", file, file.name);
    }
  }
  if (payload.skip) {
    fd.append("skip", "true");
  }
  fd.append("lang", payload.lang ?? "vi");
  return requestJson<OnboardingAgentTurnResponse>("/api/v1/onboarding/agent/turn", {
    method: "POST",
    token,
    formData: fd,
  });
}

export function goBackOnboardingAgent(
  token: string,
  sessionId: string
): Promise<OnboardingAgentTurnResponse> {
  return requestJson<OnboardingAgentTurnResponse>("/api/v1/onboarding/agent/back", {
    method: "POST",
    token,
    body: { session_id: sessionId },
  });
}

export function commitOnboardingAgent(
  token: string,
  payload: CommitOnboardingAgentPayload
): Promise<OnboardingResponse> {
  return requestJson<OnboardingResponse>("/api/v1/onboarding/agent/commit", {
    method: "POST",
    token,
    body: payload,
  });
}

export function loginDevUser(payload: {
  email: string;
  display_name?: string;
  base_currency?: string;
  timezone?: string;
}): Promise<AuthTokenResponse> {
  return requestJson<AuthTokenResponse>("/api/v1/auth/dev-token", {
    method: "POST",
    body: payload,
  });
}

export function getMe(token: string): Promise<UserProfile> {
  return requestJson<UserProfile>("/api/v1/auth/me", { token });
}

export function updateMe(
  token: string,
  payload: {
    display_name?: string;
    base_currency?: string;
    timezone?: string;
    monthly_savings_target?: string;
    monthly_income?: string;
    budget_mode?: BudgetMode;
    cycle_start_day?: number;
    onboarding_completed?: boolean;
  }
): Promise<UserProfile> {
  return requestJson<UserProfile>("/api/v1/auth/me", {
    method: "PATCH",
    token,
    body: payload,
  });
}

export function confirmEmailForwarding(token: string): Promise<UserProfile> {
  return requestJson<UserProfile>("/api/v1/auth/confirm-forwarding", {
    method: "POST",
    token,
  });
}

// ---------------------------------------------------------------------------
// Ledger, Safe-to-Spend, Accounts, Reconciliation, Categories, Alerts
// ---------------------------------------------------------------------------

export function getSafeToSpend(token: string): Promise<SafeToSpendResult> {
  return requestJson<SafeToSpendResult>("/api/v1/ledger/safe-to-spend", { token });
}

export function getSpendingBreakdown(
  token: string,
  options: {
    period?: "current_cycle" | "previous_cycle";
    include_trip_accounts?: boolean;
    exclude_non_expense?: boolean;
  } = {}
): Promise<SpendingBreakdownResult> {
  const params = new URLSearchParams();
  if (options.period) params.set("period", options.period);
  if (options.include_trip_accounts !== undefined) {
    params.set("include_trip_accounts", String(options.include_trip_accounts));
  }
  if (options.exclude_non_expense !== undefined) {
    params.set("exclude_non_expense", String(options.exclude_non_expense));
  }
  const qs = params.toString();
  return requestJson<SpendingBreakdownResult>(
    `/api/v1/ledger/spending-breakdown${qs ? `?${qs}` : ""}`,
    { token }
  );
}

export function getTransactions(
  token: string,
  limitOrOptions:
    | number
    | {
        limit?: number;
        start_date?: string;
        end_date?: string;
        category_slug?: string;
        exclude_non_expense?: boolean;
        include_trip_accounts?: boolean;
      } = 150
): Promise<TransactionItem[]> {
  const params = new URLSearchParams();
  if (typeof limitOrOptions === "number") {
    params.set("limit", String(limitOrOptions));
  } else {
    params.set("limit", String(limitOrOptions.limit ?? 150));
    if (limitOrOptions.start_date) params.set("start_date", limitOrOptions.start_date);
    if (limitOrOptions.end_date) params.set("end_date", limitOrOptions.end_date);
    if (limitOrOptions.category_slug) params.set("category_slug", limitOrOptions.category_slug);
    if (limitOrOptions.exclude_non_expense !== undefined) {
      params.set("exclude_non_expense", String(limitOrOptions.exclude_non_expense));
    }
    if (limitOrOptions.include_trip_accounts !== undefined) {
      params.set("include_trip_accounts", String(limitOrOptions.include_trip_accounts));
    }
  }
  return requestJson<TransactionItem[]>(
    `/api/v1/ledger/transactions?${params.toString()}`,
    { token }
  );
}

export function getObligations(token: string): Promise<ObligationItem[]> {
  return requestJson<ObligationItem[]>("/api/v1/ledger/obligations", { token });
}

export function createObligation(
  token: string,
  payload: {
    name: string;
    merchant_pattern: string;
    amount: string;
    currency: string;
    cadence: "monthly" | "yearly" | "weekly";
    next_due_date: string;
    is_confirmed?: boolean;
  }
): Promise<ObligationItem> {
  return requestJson<ObligationItem>("/api/v1/ledger/obligations", {
    method: "POST",
    token,
    body: payload,
  });
}

export function updateObligation(
  token: string,
  obligationId: string,
  payload: {
    name?: string;
    amount?: string;
    cadence?: "monthly" | "yearly" | "weekly";
    next_due_date?: string;
    is_confirmed?: boolean;
  }
): Promise<ObligationItem> {
  return requestJson<ObligationItem>(`/api/v1/ledger/obligations/${obligationId}`, {
    method: "PATCH",
    token,
    body: payload,
  });
}

export function deleteObligation(token: string, obligationId: string): Promise<void> {
  return requestJson<void>(`/api/v1/ledger/obligations/${obligationId}`, {
    method: "DELETE",
    token,
  });
}

export function updateTransaction(
  token: string,
  txId: string,
  payload: {
    category_id?: string;
    tx_type?: TxType;
    merchant_normalized?: string;
  }
): Promise<TransactionItem> {
  return requestJson<TransactionItem>(`/api/v1/ledger/transactions/${txId}`, {
    method: "PATCH",
    token,
    body: payload,
  });
}

export function getAccounts(token: string): Promise<AccountItem[]> {
  return requestJson<AccountItem[]>("/api/v1/accounts", { token });
}

export function createAccount(
  token: string,
  payload: {
    name: string;
    institution?: string;
    currency: string;
    account_type: "bank" | "credit_card" | "e_wallet" | "cash";
    current_balance: string;
  }
): Promise<AccountItem> {
  return requestJson<AccountItem>("/api/v1/accounts", {
    method: "POST",
    token,
    body: payload,
  });
}

export function reconcileAccount(
  token: string,
  accountId: string,
  payload: { actual_balance: string; note?: string }
): Promise<ReconciliationResult> {
  return requestJson<ReconciliationResult>(
    `/api/v1/accounts/${accountId}/reconcile`,
    {
      method: "POST",
      token,
      body: payload,
    }
  );
}

export function getCategories(token: string): Promise<CategoryItem[]> {
  return requestJson<CategoryItem[]>("/api/v1/ledger/categories", { token });
}

export function getFxRate(
  token: string,
  fromCurrency: string,
  toCurrency: string
): Promise<FxQuote> {
  return requestJson<FxQuote>(
    `/api/v1/ledger/fx-rates?from_currency=${encodeURIComponent(fromCurrency)}&to_currency=${encodeURIComponent(toCurrency)}`,
    { token }
  );
}

export function getAlerts(token: string): Promise<ProactiveAlertItem[]> {
  return requestJson<ProactiveAlertItem[]>("/api/v1/alerts", { token });
}

export function dismissAlert(
  token: string,
  alertId: string
): Promise<ProactiveAlertItem> {
  return requestJson<ProactiveAlertItem>(`/api/v1/alerts/${alertId}/dismiss`, {
    method: "POST",
    token,
  });
}

// ---------------------------------------------------------------------------
// HITL Queue
// ---------------------------------------------------------------------------

export function getPendingHitl(token: string): Promise<PendingHITLItem[]> {
  return requestJson<PendingHITLItem[]>("/api/v1/hitl/pending", { token });
}

export function confirmHitlItem(
  token: string,
  txId: string,
  payload: {
    category_slug?: string;
    category_id?: string;
    tx_type?: TxType;
    merchant_normalized?: string;
    create_rule?: boolean;
  }
): Promise<HITLFeedbackResult> {
  return requestJson<HITLFeedbackResult>(`/api/v1/hitl/${txId}/confirm`, {
    method: "POST",
    token,
    body: payload,
  });
}

// ---------------------------------------------------------------------------
// Ingestion & Opt-In Parse-Error Report
// ---------------------------------------------------------------------------

export function ingestMultimodal(
  token: string,
  payload: {
    channel: "receipt_photo" | "voice" | "quick_text";
    text?: string;
    source_hint?: string;
    file?: File | Blob;
    filename?: string;
  }
): Promise<IngestResult> {
  const fd = new FormData();
  fd.append("channel", payload.channel);
  if (payload.text) fd.append("text", payload.text);
  if (payload.source_hint) fd.append("source_hint", payload.source_hint);
  if (payload.file) {
    const name =
      payload.file instanceof File && payload.file.name
        ? payload.file.name
        : (payload.filename ?? "capture.bin");
    fd.append("file", payload.file, name);
  }
  return requestJson<IngestResult>("/api/v1/ingest/multimodal", {
    method: "POST",
    token,
    formData: fd,
  });
}

export function ingestStatement(
  token: string,
  file: File,
  currencyHint?: string
): Promise<IngestResult> {
  const fd = new FormData();
  fd.append("file", file, file.name);
  if (currencyHint) fd.append("currency_hint", currencyHint);
  return requestJson<IngestResult>("/api/v1/ingest/statement", {
    method: "POST",
    token,
    formData: fd,
  });
}

export function previewRedaction(
  token: string,
  snippet: string
): Promise<RedactionPreviewResponse> {
  return requestJson<RedactionPreviewResponse>("/api/v1/ingest/preview-redaction", {
    method: "POST",
    token,
    body: { snippet },
  });
}

export function reportParseError(
  token: string,
  payload: {
    transaction_id?: string | null;
    source_channel: SourceChannel;
    error_category:
      | "wrong_amount"
      | "wrong_currency"
      | "wrong_merchant"
      | "wrong_date"
      | "wrong_type"
      | "duplicate_missed"
      | "other";
    redacted_snippet: string;
    expected_note?: string;
    user_confirmed_redacted: boolean;
  }
): Promise<ParseErrorReportResponse> {
  return requestJson<ParseErrorReportResponse>("/api/v1/ingest/report-parse-error", {
    method: "POST",
    token,
    body: payload,
  });
}

// ---------------------------------------------------------------------------
// AI Copilot Threads, HITL Actions, Voice & SSE Streaming (`/api/v1/agent`)
// ---------------------------------------------------------------------------

export function getCurrentAgentThread(token: string): Promise<AgentThreadResponse> {
  return requestJson<AgentThreadResponse>("/api/v1/agent/threads/current", { token });
}

export function resetAgentThread(token: string): Promise<AgentThreadResponse> {
  return requestJson<AgentThreadResponse>("/api/v1/agent/threads/reset", {
    method: "POST",
    token,
  });
}

export function confirmAgentAction(
  token: string,
  proposalId: string,
  options?: {
    category_overrides?: Record<string, string>;
    role_overrides?: Record<string, "expense" | "transfer" | "income" | "refund">;
    excluded_row_refs?: string[];
    acknowledged_reconciliation_warning?: boolean;
  }
): Promise<ActionConfirmResponse> {
  const bodyObj: Record<string, unknown> = {};
  if (options?.category_overrides && Object.keys(options.category_overrides).length > 0) {
    bodyObj.category_overrides = options.category_overrides;
  }
  if (options?.role_overrides && Object.keys(options.role_overrides).length > 0) {
    bodyObj.role_overrides = options.role_overrides;
  }
  if (options?.excluded_row_refs && options.excluded_row_refs.length > 0) {
    bodyObj.excluded_row_refs = options.excluded_row_refs;
  }
  if (options?.acknowledged_reconciliation_warning) {
    bodyObj.acknowledged_reconciliation_warning = true;
  }
  return requestJson<ActionConfirmResponse>(
    `/api/v1/agent/actions/${proposalId}/confirm`,
    {
      method: "POST",
      token,
      ...(Object.keys(bodyObj).length > 0 ? { body: bodyObj } : {}),
    }
  );
}

export function proposeAgentAttachments(
  token: string,
  payload: {
    files: File[];
    threadId?: string | null;
    caption?: string;
    locale?: "vi" | "en" | "ja";
    pdfPassword?: string;
  }
): Promise<AgentChatResponse> {
  const fd = new FormData();
  for (const file of payload.files) {
    fd.append("files", file, file.name);
  }
  if (payload.threadId) fd.append("thread_id", payload.threadId);
  if (payload.caption && payload.caption.trim()) {
    fd.append("caption", payload.caption.trim());
  }
  if (payload.locale) fd.append("locale", payload.locale);
  if (payload.pdfPassword) fd.append("pdf_password", payload.pdfPassword);
  return requestJson<AgentChatResponse>("/api/v1/agent/attachments/propose", {
    method: "POST",
    token,
    formData: fd,
  });
}

export async function streamProposeAgentAttachments(
  token: string,
  payload: {
    files: File[];
    threadId?: string | null;
    caption?: string;
    locale?: "vi" | "en" | "ja";
    pdfPassword?: string;
  },
  onEvent: (event: AttachmentStreamEvent) => void
): Promise<AgentChatResponse> {
  const fd = new FormData();
  for (const file of payload.files) {
    fd.append("files", file, file.name);
  }
  if (payload.threadId) fd.append("thread_id", payload.threadId);
  if (payload.caption && payload.caption.trim()) {
    fd.append("caption", payload.caption.trim());
  }
  if (payload.locale) fd.append("locale", payload.locale);
  if (payload.pdfPassword) fd.append("pdf_password", payload.pdfPassword);

  const res = await fetch(`${API_BASE}/api/v1/agent/attachments/propose/stream`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: "text/event-stream",
    },
    body: fd,
  });

  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const err = (await res.json()) as { detail?: string };
      if (err?.detail) detail = String(err.detail);
    } catch {
      // ignore
    }
    throw new ApiError(detail, res.status);
  }

  if (!res.body) {
    throw new ApiError("Streaming body unavailable", 500);
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let finalResponse: AgentChatResponse | null = null;
  let streamError: ApiError | null = null;

  const processBlock = (block: string) => {
    const lines = block.split(/\r?\n/);
    const dataLines: string[] = [];
    for (const line of lines) {
      if (line.startsWith("data:")) {
        dataLines.push(line.slice(5).trimStart());
      }
    }
    if (dataLines.length === 0) return;
    try {
      const parsed = JSON.parse(dataLines.join("\n")) as AttachmentStreamEvent;
      if (parsed && typeof parsed === "object" && "event" in parsed) {
        onEvent(parsed);
        if (parsed.event === "final") {
          finalResponse = parsed.response;
        } else if (parsed.event === "error") {
          streamError = new ApiError(parsed.detail || "Upload failed", parsed.status_code || 500);
        }
      }
    } catch {
      // ignore malformed chunk
    }
  };

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let sepIdx = buffer.indexOf("\n\n");
    while (sepIdx !== -1) {
      const block = buffer.slice(0, sepIdx);
      buffer = buffer.slice(sepIdx + 2);
      if (block.trim()) processBlock(block);
      sepIdx = buffer.indexOf("\n\n");
    }
  }
  if (buffer.trim()) processBlock(buffer);

  if (streamError) {
    throw streamError;
  }
  if (!finalResponse) {
    throw new ApiError("No final response received from statement stream", 500);
  }
  return finalResponse;
}

export function cancelAgentAction(
  token: string,
  proposalId: string
): Promise<ActionProposalCardData> {
  return requestJson<ActionProposalCardData>(
    `/api/v1/agent/actions/${proposalId}/cancel`,
    {
      method: "POST",
      token,
    }
  );
}

export function transcribeAgentVoice(
  token: string,
  audio: Blob,
  filename = "copilot-voice.webm"
): Promise<{ transcript: string }> {
  const fd = new FormData();
  fd.append("file", audio, filename);
  return requestJson<{ transcript: string }>("/api/v1/agent/transcribe", {
    method: "POST",
    token,
    formData: fd,
  });
}

export async function streamAgentChat(
  token: string,
  question: string,
  onEvent: (event: AgentStreamEvent) => void,
  locale?: "vi" | "en" | "ja",
  threadId?: string | null,
  excludeEntity?: ExcludeEntityPayload | null
): Promise<void> {
  const reqBody: Record<string, unknown> = { question };
  if (locale) reqBody.locale = locale;
  if (threadId) reqBody.thread_id = threadId;
  if (excludeEntity) reqBody.exclude_entity = excludeEntity;

  const res = await fetch(`${API_BASE}/api/v1/agent/chat/stream`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
      Accept: "text/event-stream",
    },
    body: JSON.stringify(reqBody),
  });

  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const err = (await res.json()) as { detail?: string };
      if (err?.detail) detail = String(err.detail);
    } catch {
      // ignore
    }
    throw new ApiError(detail, res.status);
  }

  if (!res.body) {
    throw new ApiError("Streaming body unavailable", 500);
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  const processBlock = (block: string) => {
    const lines = block.split(/\r?\n/);
    const dataLines: string[] = [];
    for (const line of lines) {
      if (line.startsWith("data:")) {
        dataLines.push(line.slice(5).trimStart());
      }
    }
    if (dataLines.length === 0) return;
    const rawData = dataLines.join("\n");
    try {
      const parsed = JSON.parse(rawData) as AgentStreamEvent;
      if (parsed && typeof parsed === "object" && "event" in parsed) {
        onEvent(parsed);
      }
    } catch {
      // ignore malformed chunk
    }
  };

  while (true) {
    const { done, value } = await reader.read();
    if (done) {
      break;
    }
    buffer += decoder.decode(value, { stream: true });
    let sepIdx = buffer.indexOf("\n\n");
    while (sepIdx !== -1) {
      const block = buffer.slice(0, sepIdx);
      buffer = buffer.slice(sepIdx + 2);
      if (block.trim()) {
        processBlock(block);
      }
      sepIdx = buffer.indexOf("\n\n");
    }
  }

  if (buffer.trim()) {
    processBlock(buffer);
  }
}

// ---------------------------------------------------------------------------
// Recruiter AI Engineering Showcase & Telemetry
// ---------------------------------------------------------------------------

export function getSandboxTelemetry(token: string): Promise<SandboxTelemetryResponse> {
  return requestJson<SandboxTelemetryResponse>("/api/v1/sandbox/telemetry", { token });
}

export function simulateTemplateDrift(token: string): Promise<DriftSimulationResponse> {
  return requestJson<DriftSimulationResponse>("/api/v1/sandbox/simulate-drift", {
    method: "POST",
    token,
  });
}

export function simulatePromptInjection(token: string): Promise<InjectionSimulationResponse> {
  return requestJson<InjectionSimulationResponse>("/api/v1/sandbox/simulate-injection", {
    method: "POST",
    token,
  });
}
