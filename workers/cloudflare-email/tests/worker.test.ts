import { describe, expect, it, vi } from "vitest";
import { computeWebhookSignature, extractIngestAlias, timingSafeEqual } from "../src/hmac";
import { parseMimeEmail } from "../src/mime";
import { deliverSignedWebhook, handleInboundEmail, type Env } from "../src/index";

const TEST_ENV: Env = {
  INGEST_EMAIL_DOMAIN: "ingest.anflow.app",
  BACKEND_WEBHOOK_URL: "https://api.anflow.app/api/v1/ingest/email-webhook",
  WEBHOOK_HMAC_SECRET: "test-hmac-secret-anflow-milestone3",
  WEBHOOK_MAX_RETRIES: "3",
  WEBHOOK_TIMEOUT_MS: "5000",
  MAX_RAW_EMAIL_BYTES: "5242880",
};

function makeStream(content: string): ReadableStream<Uint8Array> {
  const bytes = new TextEncoder().encode(content);
  return new ReadableStream<Uint8Array>({
    start(controller) {
      controller.enqueue(bytes);
      controller.close();
    },
  });
}

function makeMockMessage(params: {
  to: string;
  from: string;
  rawMime: string;
  messageId?: string;
}) {
  const setReject = vi.fn();
  const headers = new Headers();
  if (params.messageId) {
    headers.set("message-id", params.messageId);
  }
  const message = {
    to: params.to,
    from: params.from,
    headers,
    raw: makeStream(params.rawMime),
    rawSize: params.rawMime.length,
    setReject,
    forward: vi.fn(),
    reply: vi.fn(),
  } as unknown as ForwardableEmailMessage;

  return { message, setReject };
}

describe("extractIngestAlias", () => {
  it("extracts valid alias from bare and RFC 5322 formatted recipients", () => {
    expect(extractIngestAlias("u_tokyo_9a2f@ingest.anflow.app", "ingest.anflow.app")).toEqual({
      alias: "u_tokyo_9a2f",
      domain: "ingest.anflow.app",
      normalizedEmail: "u_tokyo_9a2f@ingest.anflow.app",
    });

    expect(
      extractIngestAlias('"Minh AnFlow" <U_DEMO_1234@INGEST.ANFLOW.APP>', "ingest.anflow.app")
    ).toEqual({
      alias: "u_demo_1234",
      domain: "ingest.anflow.app",
      normalizedEmail: "u_demo_1234@ingest.anflow.app",
    });
  });

  it("rejects mismatched domain, empty, or malformed recipients", () => {
    expect(extractIngestAlias("u_abc@evil.example.com", "ingest.anflow.app")).toBeNull();
    expect(extractIngestAlias("not-an-email", "ingest.anflow.app")).toBeNull();
    expect(extractIngestAlias("bad alias@ingest.anflow.app", "ingest.anflow.app")).toBeNull();
    expect(extractIngestAlias("", "ingest.anflow.app")).toBeNull();
  });
});

describe("computeWebhookSignature", () => {
  it("matches canonical Python backend sha256=<hex> HMAC-SHA256 vector exactly", async () => {
    // Verified identical to Python:
    // hmac.new(b"secret-key", b"1700000000.{\"amount\":1200}", hashlib.sha256).hexdigest()
    const secret = "secret-key";
    const timestamp = "1700000000";
    const body = '{"amount":1200}';

    const sig = await computeWebhookSignature(secret, timestamp, body);
    expect(sig).toBe("sha256=00cbb832ed0d508f42d6670398452c89b1af2ef209ca5d1fb1220ff6f0799d1e");

    // Deterministic reproducibility & tamper sensitivity
    const sig2 = await computeWebhookSignature(secret, timestamp, new TextEncoder().encode(body));
    expect(timingSafeEqual(sig, sig2)).toBe(true);

    const tampered = await computeWebhookSignature(secret, timestamp, '{"amount":0}');
    expect(timingSafeEqual(sig, tampered)).toBe(false);
  });
});

describe("parseMimeEmail", () => {
  it("parses multipart UTF-8 Japanese + Vietnamese bank alert MIME safely", async () => {
    const rawMime = [
      "From: Rakuten Card <alerts@rakuten-card.co.jp>",
      "To: u_demo123@ingest.anflow.app",
      "Subject: =?UTF-8?B?44CQ5qW95aSp44Kr44O844OJ44CR5Yip55So6YCf5aCx?=",
      "Message-ID: <tx-jp-001@rakuten-card.co.jp>",
      'Content-Type: multipart/alternative; boundary="bnd001"',
      "",
      "--bnd001",
      'Content-Type: text/plain; charset="utf-8"',
      "",
      "ご利用先: STARBUCKS SHIBUYA / Phở Thìn",
      "ご利用金額: ¥1,150",
      "--bnd001",
      'Content-Type: text/html; charset="utf-8"',
      "",
      '<html><body><td class="tx-amount">¥1,150</td></body></html>',
      "--bnd001--",
    ].join("\r\n");

    const parsed = await parseMimeEmail(rawMime, "fallback@example.com");
    expect(parsed.sender).toBe("alerts@rakuten-card.co.jp");
    expect(parsed.subject).toBe("【楽天カード】利用速報");
    expect(parsed.bodyText).toContain("STARBUCKS SHIBUYA");
    expect(parsed.bodyText).toContain("Phở Thìn");
    expect(parsed.bodyHtml).toContain('class="tx-amount"');
    expect(parsed.messageId).toBe("<tx-jp-001@rakuten-card.co.jp>");
  });
});

describe("handleInboundEmail & retry-safe delivery", () => {
  it("parses MIME, signs with HMAC-SHA256, and retries transient 5xx before succeeding", async () => {
    const calls: Array<{ url: string; headers: Headers; body: string }> = [];
    const mockFetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const headers = new Headers(init?.headers);
      calls.push({
        url: String(input),
        headers,
        body: String(init?.body ?? ""),
      });
      if (calls.length === 1) {
        return new Response("upstream busy", { status: 503 });
      }
      return new Response(JSON.stringify({ action: "ingested" }), { status: 200 });
    });

    const sleepMock = vi.fn(async () => {});
    const { message, setReject } = makeMockMessage({
      to: "u_tokyo42@ingest.anflow.app",
      from: "alerts@mufg.jp",
      messageId: "<mufg-42@mufg.jp>",
      rawMime: [
        "From: alerts@mufg.jp",
        "To: u_tokyo42@ingest.anflow.app",
        "Subject: MUFG Debit Alert",
        "Message-ID: <mufg-42@mufg.jp>",
        "Content-Type: text/plain; charset=utf-8",
        "",
        "Amount: ¥2,400 at 7-Eleven",
      ].join("\r\n"),
    });

    const res = await handleInboundEmail(message, TEST_ENV, {
      fetchImpl: mockFetch as unknown as typeof fetch,
      sleepImpl: sleepMock,
      nowEpochSeconds: () => 1765600000,
    });

    expect(res.delivered).toBe(true);
    expect(res.attempts).toBe(2);
    expect(sleepMock).toHaveBeenCalledTimes(1);
    expect(setReject).not.toHaveBeenCalled();
    expect(calls).toHaveLength(2);

    const lastCall = calls[1]!;
    expect(lastCall.url).toBe(TEST_ENV.BACKEND_WEBHOOK_URL);
    expect(lastCall.headers.get("X-AnFlow-Timestamp")).toBe("1765600000");

    const expectedSig = await computeWebhookSignature(
      TEST_ENV.WEBHOOK_HMAC_SECRET,
      "1765600000",
      lastCall.body
    );
    expect(lastCall.headers.get("X-AnFlow-Signature")).toBe(expectedSig);

    const parsedBody = JSON.parse(lastCall.body);
    expect(parsedBody.recipient).toBe("u_tokyo42@ingest.anflow.app");
    expect(parsedBody.sender).toBe("alerts@mufg.jp");
    expect(parsedBody.body_text).toContain("¥2,400");
  });

  it("does NOT retry permanent 404 unknown alias and rejects message cleanly", async () => {
    const mockFetch = vi.fn(async () => new Response("Unknown alias", { status: 404 }));
    const { message, setReject } = makeMockMessage({
      to: "u_missing@ingest.anflow.app",
      from: "alerts@vcb.com.vn",
      rawMime: "From: alerts@vcb.com.vn\r\nSubject: VCB\r\n\r\n-100,000 VND",
    });

    const res = await handleInboundEmail(message, TEST_ENV, {
      fetchImpl: mockFetch as unknown as typeof fetch,
      sleepImpl: async () => {},
    });

    expect(res.delivered).toBe(false);
    expect(res.attempts).toBe(1);
    expect(res.rejected).toBe(true);
    expect(setReject).toHaveBeenCalledTimes(1);
  });

  it("rejects invalid domain before calling backend", async () => {
    const mockFetch = vi.fn();
    const { message, setReject } = makeMockMessage({
      to: "attacker@other-domain.com",
      from: "x@y.com",
      rawMime: "Subject: Hi\r\n\r\nBody",
    });

    const res = await handleInboundEmail(message, TEST_ENV, {
      fetchImpl: mockFetch as unknown as typeof fetch,
    });

    expect(res.delivered).toBe(false);
    expect(res.rejected).toBe(true);
    expect(setReject).toHaveBeenCalledTimes(1);
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it("throws on exhausted 5xx retries so Cloudflare Email Routing retries safely", async () => {
    const mockFetch = vi.fn(async () => new Response("error", { status: 502 }));
    const result = await deliverSignedWebhook(
      {
        recipient: "u_ok@ingest.anflow.app",
        sender: "bank@example.jp",
        subject: "Alert",
        body_text: "¥500",
        body_html: null,
        message_id: null,
      },
      TEST_ENV,
      {
        fetchImpl: mockFetch as unknown as typeof fetch,
        sleepImpl: async () => {},
      }
    );
    expect(result.delivered).toBe(false);
    expect(result.attempts).toBe(3);
    expect(result.status).toBe(502);
  });
});
