/**
 * Safe MIME email parser for Cloudflare Email Workers using `postal-mime`.
 *
 * Enforces strict byte bounds and drops attachments so only text/HTML needed for
 * Tier 0 local privacy gating & Pillar 1 extraction is forwarded transiently.
 */

import PostalMime from "postal-mime";

export interface ParsedInboundEmail {
  sender: string;
  subject: string;
  bodyText: string;
  bodyHtml: string | null;
  messageId: string | null;
  receivedAt: string | null;
}

const DEFAULT_MAX_BYTES = 5 * 1024 * 1024; // 5 MiB
const MAX_TEXT_CHARS = 250_000;
const MAX_HTML_CHARS = 500_000;

/**
 * Read a ReadableStream<Uint8Array> up to `maxBytes`, aborting cleanly if oversized.
 */
export async function readBoundedStream(
  stream: ReadableStream<Uint8Array>,
  maxBytes: number = DEFAULT_MAX_BYTES
): Promise<Uint8Array> {
  const reader = stream.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) {
        break;
      }
      if (!value) {
        continue;
      }
      total += value.byteLength;
      if (total > maxBytes) {
        throw new Error(`Inbound email exceeds max size (${maxBytes} bytes)`);
      }
      chunks.push(value);
    }
  } finally {
    reader.releaseLock();
  }

  const combined = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    combined.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return combined;
}

/**
 * Parse raw RFC 5322 MIME bytes into AnFlow's normalized webhook fields.
 */
export async function parseMimeEmail(
  rawEmail: Uint8Array | ArrayBuffer | string,
  fallbackSender: string,
  fallbackMessageId?: string | null
): Promise<ParsedInboundEmail> {
  const parser = new PostalMime({
    maxNestingDepth: 20,
    maxHeadersSize: 128 * 1024,
  });

  const parsed = await parser.parse(rawEmail);

  const headerSender = parsed.from?.address?.trim();
  const sender = headerSender || fallbackSender.trim() || "unknown@invalid.local";
  const subject = (parsed.subject ?? "").trim().slice(0, 1000);
  const bodyText = (parsed.text ?? "").slice(0, MAX_TEXT_CHARS);
  const rawHtml = parsed.html ? parsed.html.slice(0, MAX_HTML_CHARS) : null;
  const rawMsgId = (parsed.messageId ?? fallbackMessageId ?? "").trim();
  const messageId = rawMsgId ? rawMsgId.slice(0, 255) : null;
  let receivedAt: string | null = null;
  if (parsed.date) {
    const dt = new Date(parsed.date);
    if (!Number.isNaN(dt.getTime())) {
      receivedAt = dt.toISOString();
    }
  }

  return {
    sender,
    subject,
    bodyText,
    bodyHtml: rawHtml,
    messageId,
    receivedAt,
  };
}
