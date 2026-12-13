import type {
  AccountItem,
  AgentStreamEvent,
  AuthTokenResponse,
  CategoryItem,
  DriftSimulationResponse,
  FxQuote,
  HITLFeedbackResult,
  IngestResult,
  InjectionSimulationResponse,
  OnboardingRequest,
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
  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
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
    try {
      const errJson = (await res.json()) as { detail?: string };
      if (errJson?.detail) detail = String(errJson.detail);
    } catch {
      // ignore parse failure
    }
    throw new ApiError(detail, res.status);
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

export function completeOnboarding(
  token: string,
  payload: OnboardingRequest
): Promise<OnboardingResponse> {
  return requestJson<OnboardingResponse>("/api/v1/auth/onboarding", {
    method: "POST",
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

export function getTransactions(
  token: string,
  limit = 150
): Promise<TransactionItem[]> {
  return requestJson<TransactionItem[]>(
    `/api/v1/ledger/transactions?limit=${limit}`,
    { token }
  );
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
    channel: "batch_screenshot" | "receipt_photo" | "voice" | "quick_text";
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
    fd.append("file", payload.file, payload.filename ?? "capture.bin");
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
// AI Analyst SSE Streaming (`POST /api/v1/agent/chat/stream`)
// ---------------------------------------------------------------------------

export async function streamAgentChat(
  token: string,
  question: string,
  onEvent: (event: AgentStreamEvent) => void,
  locale?: "vi" | "en" | "ja"
): Promise<void> {
  const res = await fetch(`${API_BASE}/api/v1/agent/chat/stream`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
      Accept: "text/event-stream",
    },
    body: JSON.stringify(locale ? { question, locale } : { question }),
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
