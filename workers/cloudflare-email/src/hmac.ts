/**
 * HMAC-SHA256 webhook signing and ingest alias extraction for AnFlow Cloudflare Email Worker.
 *
 * Signature protocol (byte-for-byte compatible with `backend/app/core/security.py`):
 *   payload = UTF8("<unix_timestamp>.") || raw_body_bytes
 *   X-AnFlow-Timestamp: <unix_timestamp>
 *   X-AnFlow-Signature: sha256=<lowercase_hex_hmac_sha256>
 */

const ALIAS_LOCAL_PART_RE = /^[a-z0-9][a-z0-9._-]{1,63}$/;
const ANGLE_ADDR_RE = /<([^<>@\s]+@[^<>@\s]+)>/;

export interface ExtractedAlias {
  alias: string;
  domain: string;
  normalizedEmail: string;
}

/**
 * Extract and validate an AnFlow recipient ingest alias (e.g. `u_abc123@ingest.anflow.app`).
 */
export function extractIngestAlias(
  recipient: string,
  expectedDomain?: string
): ExtractedAlias | null {
  const raw = (recipient || "").trim();
  if (!raw) {
    return null;
  }

  const angleMatch = ANGLE_ADDR_RE.exec(raw);
  const candidate = (angleMatch?.[1] ?? raw).trim().toLowerCase();

  const atIdx = candidate.indexOf("@");
  if (atIdx <= 0 || atIdx !== candidate.lastIndexOf("@")) {
    return null;
  }

  const localPart = candidate.slice(0, atIdx).trim();
  const domain = candidate.slice(atIdx + 1).trim();

  if (!localPart || !domain || !ALIAS_LOCAL_PART_RE.test(localPart)) {
    return null;
  }

  if (expectedDomain && domain !== expectedDomain.trim().toLowerCase()) {
    return null;
  }

  return {
    alias: localPart,
    domain,
    normalizedEmail: `${localPart}@${domain}`,
  };
}

/**
 * Convert raw bytes to lowercase hexadecimal string.
 */
function bytesToHex(bytes: Uint8Array): string {
  let out = "";
  for (let i = 0; i < bytes.length; i += 1) {
    out += (bytes[i] ?? 0).toString(16).padStart(2, "0");
  }
  return out;
}

/**
 * Compute canonical `sha256=<hex>` HMAC-SHA256 signature over `<timestamp>.<raw_body>`.
 */
export async function computeWebhookSignature(
  secret: string,
  timestamp: string,
  rawBody: Uint8Array | string
): Promise<string> {
  const encoder = new TextEncoder();
  const keyBytes = encoder.encode(secret);
  const prefixBytes = encoder.encode(`${timestamp}.`);
  const bodyBytes = typeof rawBody === "string" ? encoder.encode(rawBody) : rawBody;

  const signedPayload = new Uint8Array(prefixBytes.length + bodyBytes.length);
  signedPayload.set(prefixBytes, 0);
  signedPayload.set(bodyBytes, prefixBytes.length);

  const cryptoKey = await crypto.subtle.importKey(
    "raw",
    keyBytes,
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"]
  );

  const sigBuffer = await crypto.subtle.sign("HMAC", cryptoKey, signedPayload);
  return `sha256=${bytesToHex(new Uint8Array(sigBuffer))}`;
}

/**
 * Constant-time string comparison for signature verification in tests and diagnostics.
 */
export function timingSafeEqual(a: string, b: string): boolean {
  if (a.length !== b.length) {
    return false;
  }
  let diff = 0;
  for (let i = 0; i < a.length; i += 1) {
    diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  }
  return diff === 0;
}
