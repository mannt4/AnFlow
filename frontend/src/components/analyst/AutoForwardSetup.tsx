"use client";

import React, { useEffect, useRef, useState } from "react";
import {
  Check,
  ChevronDown,
  ChevronUp,
  Copy,
  ExternalLink,
  Info,
  Mail,
  ShieldCheck,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { confirmEmailForwarding } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
import type { UserProfile } from "@/lib/types";
import { cn } from "@/lib/utils";

type ProviderKey = "gmail" | "proton";
type RegionKey = "japan" | "vietnam" | "both";

const FILTER_QUERIES: Record<RegionKey, string> = {
  japan:
    "from:(mufg.jp OR paypay-card.co.jp OR rakuten-card.co.jp OR smbc-card.com OR amazon.co.jp OR wise.com)",
  vietnam:
    "from:(grab.com OR shopee.vn OR wise.com OR apple.com OR netflix.com OR vietcombank.com.vn OR techcombank.com.vn)",
  both:
    "from:(mufg.jp OR paypay-card.co.jp OR rakuten-card.co.jp OR smbc-card.com OR amazon.co.jp OR wise.com OR grab.com OR shopee.vn OR vietcombank.com.vn)",
};

interface AutoForwardSetupProps {
  token: string;
  user: UserProfile;
  autoExpand?: boolean;
  onAutoExpandConsumed?: () => void;
  onUserUpdated: (user: UserProfile) => void;
  onToast: (text: string, tone?: "safe" | "neutral" | "warn") => void;
}

export function AutoForwardSetup({
  token,
  user,
  autoExpand = false,
  onAutoExpandConsumed,
  onUserUpdated,
  onToast,
}: AutoForwardSetupProps) {
  const { pick } = useI18n();
  const [expanded, setExpanded] = useState(
    autoExpand || user.gmail_forward_status === "pending_verification"
  );
  const [provider, setProvider] = useState<ProviderKey>("gmail");
  const [region, setRegion] = useState<RegionKey>("both");
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const sectionRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    if (autoExpand) {
      setExpanded(true);
      onAutoExpandConsumed?.();
      setTimeout(() => {
        sectionRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
      }, 60);
    }
  }, [autoExpand, onAutoExpandConsumed]);

  const handleCopy = async (text: string, key: string, toastLabel: string) => {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      document.body.removeChild(ta);
    }
    setCopiedKey(key);
    onToast(toastLabel, "safe");
    setTimeout(() => setCopiedKey(null), 1800);
  };

  const handleConfirmForwarding = async () => {
    setConfirming(true);
    try {
      const updated = await confirmEmailForwarding(token);
      onUserUpdated(updated);
      onToast(
        pick("Đã xác nhận chuyển tiếp email thành công", "Email forwarding confirmed"),
        "safe"
      );
    } catch (err) {
      onToast(
        err instanceof Error
          ? err.message
          : pick("Xác nhận thất bại", "Confirmation failed"),
        "warn"
      );
    } finally {
      setConfirming(false);
    }
  };

  const regionMeta: Record<RegionKey, { label: string; banks: string }> = {
    japan: {
      label: pick("Nhật Bản", "Japan"),
      banks: "MUFG · PayPay Card · Rakuten · SMBC · Amazon JP · Wise",
    },
    vietnam: {
      label: pick("Việt Nam", "Vietnam"),
      banks: pick(
        "Grab · Shopee · Wise · Sao kê định kỳ",
        "Grab · Shopee · Wise · Periodic statements"
      ),
    },
    both: {
      label: pick("Cả hai", "Both"),
      banks: pick(
        "Thẻ Nhật (MUFG · PayPay Card · Rakuten) + Grab · Shopee · Wise",
        "Japan cards (MUFG · PayPay Card · Rakuten) + Grab · Shopee · Wise"
      ),
    },
  };

  const preset = regionMeta[region];
  const presetQuery = FILTER_QUERIES[region];
  const isPending = user.gmail_forward_status === "pending_verification";
  const isVerified = user.gmail_forward_status === "verified";

  return (
    <section
      ref={sectionRef}
      aria-label={pick("Tự động ghi giao dịch từ Email", "Auto-Log from Email")}
      className="rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] overflow-hidden"
    >
      {/* Auto-surfaced Verification Banner whenever backend captures Gmail/Proton verify email */}
      {isPending && (
        <div
          data-testid="confirm-forwarding-banner"
          className="border-b border-[var(--border-hairline)] bg-[var(--accent-safe-soft)] px-4 py-3.5 space-y-2.5"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <ShieldCheck className="h-4 w-4 text-[var(--accent-safe)]" />
              <span className="text-xs font-semibold text-[var(--accent-safe)]">
                {pick(
                  "Đã nhận thư xác nhận chuyển tiếp",
                  "Forwarding confirmation received"
                )}
              </span>
            </div>
            {user.gmail_verify_code && (
              <span className="money-num rounded-full border border-[var(--accent-safe)]/30 bg-[var(--bg-surface)] px-2.5 py-0.5 text-xs font-semibold text-[var(--fg-primary)]">
                {pick("Mã", "Code")}: {user.gmail_verify_code}
              </span>
            )}
          </div>
          <p className="text-xs leading-relaxed text-[var(--fg-secondary)]">
            {pick(
              "AnFlow đã tự động nhận mã xác nhận chuyển tiếp email từ hộp thư của bạn và xóa ngay nội dung thư gốc. Nhấn nút bên dưới để hoàn tất.",
              "AnFlow automatically received your email forwarding confirmation and cleared the original message immediately. Tap below to finish setup."
            )}
          </p>
          <div className="flex flex-wrap items-center gap-2">
            <Button
              type="button"
              size="sm"
              disabled={confirming}
              onClick={() => void handleConfirmForwarding()}
              data-testid="confirm-forwarding-btn"
              className="text-xs font-semibold"
            >
              <Check className="h-3.5 w-3.5" />
              {confirming
                ? pick("Đang xác nhận...", "Confirming...")
                : pick("Xác nhận liên kết email", "Confirm Email Forwarding")}
            </Button>
            {user.gmail_verify_url && (
              <a
                href={user.gmail_verify_url}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex min-h-[44px] items-center gap-1.5 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3.5 text-xs font-medium text-[var(--fg-secondary)] hover:border-[var(--border-strong)]"
              >
                {pick("Mở liên kết xác nhận", "Open link")}
                <ExternalLink className="h-3 w-3" />
              </a>
            )}
          </div>
        </div>
      )}

      {/* Collapsible Header */}
      <button
        type="button"
        onClick={() => setExpanded((prev) => !prev)}
        data-testid="toggle-autoforward-setup"
        className="flex min-h-[56px] w-full items-center justify-between gap-3 px-4 py-3 text-left hover:bg-[var(--bg-elevated)]"
      >
        <div className="flex min-w-0 items-center gap-3">
          <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-elevated)]">
            <Mail className="h-4 w-4 text-[var(--fg-primary)]" />
          </div>
          <div className="min-w-0">
            <p className="truncate text-sm font-medium text-[var(--fg-primary)]">
              {pick("Tự động ghi từ Email", "Auto-log from Email")}
            </p>
            <p className="truncate text-[11px] text-[var(--fg-muted)]">
              {pick(
                "Cài trên máy tính · Không mật khẩu",
                "Desktop setup · No bank login"
              )}
            </p>
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <Badge variant={isVerified ? "safe" : isPending ? "warn" : "outline"}>
            {isVerified
              ? pick("Đã bật", "Active")
              : isPending
                ? pick("Chờ xác nhận", "Verify")
                : pick("Tùy chọn", "Optional")}
          </Badge>
          {expanded ? (
            <ChevronUp className="h-4 w-4 text-[var(--fg-muted)]" />
          ) : (
            <ChevronDown className="h-4 w-4 text-[var(--fg-muted)]" />
          )}
        </div>
      </button>

      {expanded && (
        <div className="border-t border-[var(--border-hairline)] px-4 py-4 space-y-4">
          {/* Unique Alias Box */}
          <div className="space-y-1.5">
            <span className="block text-xs font-medium text-[var(--fg-secondary)]">
              {pick(
                "Địa chỉ email nhận biên lai riêng của bạn",
                "Your private receipt email address"
              )}
            </span>
            <div className="flex items-center justify-between gap-2 rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-3.5 py-2">
              <span
                data-testid="user-ingest-alias"
                className="truncate font-mono text-xs font-medium text-[var(--fg-primary)]"
              >
                {user.ingest_email}
              </span>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() =>
                  void handleCopy(
                    user.ingest_email,
                    "alias",
                    pick("Đã sao chép địa chỉ email", "Copied email address")
                  )
                }
                className="shrink-0 text-xs font-medium"
              >
                {copiedKey === "alias" ? (
                  <Check className="h-3.5 w-3.5 text-[var(--accent-safe)]" />
                ) : (
                  <Copy className="h-3.5 w-3.5" />
                )}
                {copiedKey === "alias"
                  ? pick("Đã chép", "Copied")
                  : pick("Sao chép", "Copy")}
              </Button>
            </div>
          </div>

          {/* Provider Tabs: Gmail (Free) vs Proton Mail */}
          <div className="space-y-2.5">
            <span className="block text-xs font-medium text-[var(--fg-secondary)]">
              {pick("Hướng dẫn cài đặt theo hộp thư", "Setup guide by email provider")}
            </span>
            <div className="grid grid-cols-2 gap-2">
              <button
                type="button"
                onClick={() => setProvider("gmail")}
                className={cn(
                  "min-h-[44px] rounded-[12px] border px-3 py-2 text-left transition-colors",
                  provider === "gmail"
                    ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                    : "border-[var(--border-hairline)] bg-[var(--bg-elevated)] text-[var(--fg-secondary)]"
                )}
              >
                <p className="text-xs font-semibold">Gmail</p>
                <p className="text-[11px] opacity-80">
                  {pick("Chuyển tiếp miễn phí", "Free auto-forward")}
                </p>
              </button>
              <button
                type="button"
                onClick={() => setProvider("proton")}
                className={cn(
                  "min-h-[44px] rounded-[12px] border px-3 py-2 text-left transition-colors",
                  provider === "proton"
                    ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                    : "border-[var(--border-hairline)] bg-[var(--bg-elevated)] text-[var(--fg-secondary)]"
                )}
              >
                <p className="text-xs font-semibold">Proton Mail</p>
                <p className="text-[11px] opacity-80">
                  {pick("Gói trả phí · Plus+", "Paid · Plus / Unlimited")}
                </p>
              </button>
            </div>

            {provider === "gmail" ? (
              <ol className="space-y-1.5 rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3.5 text-xs leading-relaxed text-[var(--fg-secondary)] list-decimal list-inside">
                <li>
                  {pick("Mở Gmail trên máy tính → ", "Open Gmail on desktop → ")}
                  <strong className="text-[var(--fg-primary)]">
                    {pick(
                      "Cài đặt → Chuyển tiếp và POP/IMAP",
                      "Settings → Forwarding and POP/IMAP"
                    )}
                  </strong>
                  .
                </li>
                <li>
                  {pick("Thêm địa chỉ ", "Add ")}
                  <span className="font-mono text-[var(--fg-primary)]">
                    {user.ingest_email}
                  </span>
                  {pick(
                    " — AnFlow tự nhận mã xác nhận của Google ngay trên màn hình này.",
                    " — AnFlow receives Google's confirmation right here automatically."
                  )}
                </li>
                <li>
                  {pick(
                    "Tạo bộ lọc bằng dòng mẫu bên dưới → chọn ",
                    "Create a filter using the template below → choose "
                  )}
                  <strong className="text-[var(--fg-primary)]">
                    {pick("Chuyển tiếp đến", "Forward it to")}
                  </strong>{" "}
                  {pick("địa chỉ nhận biên lai của bạn.", "your AnFlow email.")}
                </li>
              </ol>
            ) : (
              <div className="space-y-2.5 rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3.5 text-xs leading-relaxed text-[var(--fg-secondary)]">
                <p>
                  <strong className="text-[var(--fg-primary)]">
                    Proton Mail Plus / Unlimited:
                  </strong>{" "}
                  {pick("Vào ", "Go to ")}
                  <strong className="text-[var(--fg-primary)]">
                    Settings → Filters → Add Forwarding Rule
                  </strong>{" "}
                  {pick("và chuyển tiếp email biên lai sang ", "and forward matching receipts to ")}
                  <span className="font-mono text-[var(--fg-primary)]">
                    {user.ingest_email}
                  </span>
                  .
                </p>
                <div className="rounded-[10px] border border-[var(--accent-warn)]/35 bg-[var(--accent-warn-soft)] p-2.5 text-[11px] leading-relaxed text-[var(--accent-warn)]">
                  <strong>{pick("Mẹo cho Proton miễn phí:", "Proton Free tip:")}</strong>{" "}
                  {pick(
                    "Gói miễn phí của Proton chưa hỗ trợ tự chuyển tiếp. Bạn có thể nhận thông báo thẻ MUFG / PayPay Card qua Gmail miễn phí rồi chuyển sang AnFlow, hoặc đính kèm ảnh hóa đơn / sao kê CSV-PDF trong Trợ lí AI.",
                    "Proton Free doesn't include auto-forwarding. Route Japan card alerts to a free Gmail inbox and forward to AnFlow at $0, or attach receipt photos / CSV-PDF statements in AI Copilot."
                  )}
                </div>
              </div>
            )}
          </div>

          {/* Region Filter Presets */}
          <div className="space-y-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-xs font-medium text-[var(--fg-secondary)]">
                {pick("Bộ lọc theo khu vực", "Filter preset by region")}
              </span>
              <div className="flex items-center gap-1.5">
                {(["japan", "vietnam", "both"] as RegionKey[]).map((key) => (
                  <button
                    key={key}
                    type="button"
                    onClick={() => setRegion(key)}
                    data-testid={`autoforward-region-${key}`}
                    className={cn(
                      "min-h-[44px] rounded-full border px-3.5 text-xs font-medium transition-colors",
                      region === key
                        ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                        : "border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-secondary)]"
                    )}
                  >
                    {regionMeta[key].label}
                  </button>
                ))}
              </div>
            </div>

            {/* Honest Vietnam Bank Reality Callout (aligned with docs/ROADMAP_V2.md) */}
            {(region === "vietnam" || region === "both") && (
              <div
                data-testid="vietnam-email-reality-note"
                className="flex items-start gap-2.5 rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3 text-xs leading-relaxed text-[var(--fg-secondary)]"
              >
                <Info className="mt-0.5 h-4 w-4 shrink-0 text-[var(--accent-safe)]" />
                <p>
                  {pick(
                    "Lưu ý tại Việt Nam: VCB, TPBank, Agribank, MB và MoMo thường báo biến động số dư qua thông báo trong app ngân hàng (không gửi email ngay). Bộ lọc này dùng cho Grab · Shopee · Wise · Sao kê định kỳ; còn chi tiêu hằng ngày bạn có thể gửi ảnh hóa đơn hoặc tệp sao kê CSV/PDF trực tiếp trong Trợ lí AI.",
                    "Vietnam note: VCB, TPBank, Agribank, MB, and MoMo send real-time balance alerts via in-app push notifications rather than emails. This email filter captures Grab · Shopee · Wise · periodic statements, while daily spending is fastest by attaching a receipt photo or CSV/PDF statement in AI Copilot."
                  )}
                </p>
              </div>
            )}

            <div className="rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3 space-y-2.5">
              <p className="text-[11px] font-medium text-[var(--fg-secondary)]">
                {preset.banks}
              </p>
              <p className="break-all font-mono text-[11px] leading-relaxed text-[var(--fg-primary)]">
                {presetQuery}
              </p>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() =>
                  void handleCopy(
                    presetQuery,
                    "filter",
                    pick(
                      `Đã sao chép bộ lọc ${preset.label}`,
                      `Copied ${preset.label} email filter`
                    )
                  )
                }
                className="w-full text-xs font-medium"
              >
                {copiedKey === "filter" ? (
                  <Check className="h-3.5 w-3.5 text-[var(--accent-safe)]" />
                ) : (
                  <Copy className="h-3.5 w-3.5" />
                )}
                {copiedKey === "filter"
                  ? pick("Đã sao chép bộ lọc", "Filter copied")
                  : pick("Sao chép bộ lọc 1 chạm", "Copy 1-tap filter")}
              </Button>
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
