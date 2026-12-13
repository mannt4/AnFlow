/**
 * AnFlow Cloudflare Email Worker (`*@ingest.anflow.app`).
 *
 * Receives inbound bank/receipt/verification emails, parses MIME safely in memory
 * (Zero Raw-Email Retention), signs the normalized JSON payload with HMAC-SHA256,
 * and delivers it to FastAPI `POST /api/v1/ingest/email-webhook` with retry-safe handling.
 */

import { computeWebhookSignature, extractIngestAlias } from "./hmac";
import { parseMimeEmail, readBoundedStream } from "./mime";

export interface Env {
  INGEST_EMAIL_DOMAIN: string;
  BACKEND_WEBHOOK_URL: string;
  WEBHOOK_HMAC_SECRET: string;
  WEBHOOK_MAX_RETRIES?: string;
  WEBHOOK_TIMEOUT_MS?: string;
  MAX_RAW_EMAIL_BYTES?: string;
}

export interface EmailWebhookPayload {
  recipient: string;
  sender: string;
  subject: string;
  body_text: string;
  body_html: string | null;
  message_id: string | null;
  received_at?: string | null;
}

export interface DeliveryResult {
  delivered: boolean;
  status: number;
  attempts: number;
  rejected?: boolean;
  reason?: string;
}

export interface DeliveryOptions {
  fetchImpl?: typeof fetch;
  sleepImpl?: (ms: number) => Promise<void>;
  nowEpochSeconds?: () => number;
}

const DEFAULT_RETRIES = 3;
const DEFAULT_TIMEOUT_MS = 10_000;
const DEFAULT_MAX_BYTES = 5 * 1024 * 1024;

function isRetryableStatus(status: number): boolean {
  return status === 408 || status === 429 || (status >= 500 && status <= 599);
}

function defaultSleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/**
 * Deliver signed webhook payload to AnFlow FastAPI backend with bounded exponential backoff.
 */
export async function deliverSignedWebhook(
  payload: EmailWebhookPayload,
  env: Env,
  options: DeliveryOptions = {}
): Promise<DeliveryResult> {
  const fetchImpl = options.fetchImpl ?? fetch;
  const sleepImpl = options.sleepImpl ?? defaultSleep;
  const nowEpoch = options.nowEpochSeconds ?? (() => Math.floor(Date.now() / 1000));

  const maxRetries = Math.max(1, Number.parseInt(env.WEBHOOK_MAX_RETRIES ?? "", 10) || DEFAULT_RETRIES);
  const timeoutMs = Math.max(1000, Number.parseInt(env.WEBHOOK_TIMEOUT_MS ?? "", 10) || DEFAULT_TIMEOUT_MS);

  const rawBodyStr = JSON.stringify(payload);
  const rawBodyBytes = new TextEncoder().encode(rawBodyStr);

  let lastStatus = 0;
  let lastError = "unknown_error";

  for (let attempt = 1; attempt <= maxRetries; attempt += 1) {
    const timestamp = String(nowEpoch());
    const signature = await computeWebhookSignature(env.WEBHOOK_HMAC_SECRET, timestamp, rawBodyBytes);

    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);

    try {
      const response = await fetchImpl(env.BACKEND_WEBHOOK_URL, {
        method: "POST",
        headers: {
          "Content-Type": "application/json; charset=utf-8",
          "X-AnFlow-Timestamp": timestamp,
          "X-AnFlow-Signature": signature,
          "X-AnFlow-Delivery-Attempt": String(attempt),
        },
        body: rawBodyStr,
        signal: controller.signal,
      });

      clearTimeout(timer);
      lastStatus = response.status;

      if (response.ok) {
        return {
          delivered: true,
          status: response.status,
          attempts: attempt,
        };
      }

      // Permanent 4xx failure (e.g. 404 unknown alias, 401 bad secret, 422 invalid payload) -> do NOT retry
      if (!isRetryableStatus(response.status)) {
        return {
          delivered: false,
          status: response.status,
          attempts: attempt,
          rejected: response.status === 404 || response.status === 400,
          reason: `http_${response.status}`,
        };
      }

      lastError = `http_${response.status}`;
    } catch (err) {
      clearTimeout(timer);
      lastStatus = 0;
      lastError = err instanceof Error ? err.name : "network_error";
    }

    if (attempt < maxRetries) {
      const backoffMs = Math.min(4000, 250 * 2 ** (attempt - 1));
      await sleepImpl(backoffMs);
    }
  }

  return {
    delivered: false,
    status: lastStatus,
    attempts: maxRetries,
    reason: lastError,
  };
}

/**
 * Core Cloudflare Email Routing handler (exported separately for direct unit testing).
 */
export async function handleInboundEmail(
  message: ForwardableEmailMessage,
  env: Env,
  options: DeliveryOptions = {}
): Promise<DeliveryResult> {
  if (!env.WEBHOOK_HMAC_SECRET || !env.BACKEND_WEBHOOK_URL) {
    throw new Error("Worker misconfigured: missing WEBHOOK_HMAC_SECRET or BACKEND_WEBHOOK_URL");
  }

  const expectedDomain = env.INGEST_EMAIL_DOMAIN || "ingest.anflow.app";
  const aliasInfo = extractIngestAlias(message.to, expectedDomain);
  if (!aliasInfo) {
    message.setReject("Invalid or unsupported AnFlow ingest recipient address");
    return {
      delivered: false,
      status: 400,
      attempts: 0,
      rejected: true,
      reason: "invalid_recipient_alias",
    };
  }

  const maxBytes = Number.parseInt(env.MAX_RAW_EMAIL_BYTES ?? "", 10) || DEFAULT_MAX_BYTES;
  let rawBytes: Uint8Array;
  try {
    rawBytes = await readBoundedStream(message.raw, maxBytes);
  } catch {
    message.setReject("Message exceeds AnFlow maximum inbound size");
    return {
      delivered: false,
      status: 413,
      attempts: 0,
      rejected: true,
      reason: "message_too_large",
    };
  }

  const parsed = await parseMimeEmail(
    rawBytes,
    message.from,
    message.headers.get("message-id")
  );

  const webhookPayload: EmailWebhookPayload = {
    recipient: aliasInfo.normalizedEmail,
    sender: parsed.sender,
    subject: parsed.subject,
    body_text: parsed.bodyText,
    body_html: parsed.bodyHtml,
    message_id: parsed.messageId,
    ...(parsed.receivedAt ? { received_at: parsed.receivedAt } : {}),
  };

  const result = await deliverSignedWebhook(webhookPayload, env, options);

  // Never log raw email contents or PII — log status telemetry only
  console.log(
    JSON.stringify({
      event: "anflow_email_webhook_delivery",
      delivered: result.delivered,
      status: result.status,
      attempts: result.attempts,
      reason: result.reason ?? "ok",
    })
  );

  if (!result.delivered) {
    if (result.status === 404) {
      message.setReject("Unknown AnFlow ingest recipient alias");
      return { ...result, rejected: true };
    }
    if (result.status === 0 || isRetryableStatus(result.status)) {
      // Surface transient delivery errors so Cloudflare Email Routing can retry safely
      throw new Error(`Transient AnFlow webhook delivery failure: ${result.reason ?? result.status}`);
    }
  }

  return result;
}

const worker: ExportedHandler<Env> = {
  async email(message: ForwardableEmailMessage, env: Env, _ctx: ExecutionContext): Promise<void> {
    await handleInboundEmail(message, env);
  },
};

export default worker;
