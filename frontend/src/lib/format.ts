/**
 * Deterministic multi-currency formatting helpers for JPY, VND, and USD.
 * Every monetary output should be rendered with `font-mono tabular-nums whitespace-nowrap`.
 */

const ZERO_DECIMAL_CURRENCIES = new Set(["JPY", "VND", "KRW"]);

export function toNumeric(value: string | number | null | undefined): number {
  if (value === null || value === undefined) return 0;
  if (typeof value === "number") return Number.isFinite(value) ? value : 0;
  const parsed = Number.parseFloat(String(value).replace(/,/g, ""));
  return Number.isFinite(parsed) ? parsed : 0;
}

export function currencySymbol(currency: string): string {
  switch (currency.toUpperCase()) {
    case "JPY":
      return "¥";
    case "VND":
      return "₫";
    case "USD":
      return "$";
    case "EUR":
      return "€";
    default:
      return `${currency.toUpperCase()} `;
  }
}

export function formatMoney(
  value: string | number | null | undefined,
  currency: string = "JPY",
  options?: { signed?: boolean; compact?: boolean }
): string {
  const num = toNumeric(value);
  const ccy = currency.toUpperCase();
  const isZeroDec = ZERO_DECIMAL_CURRENCIES.has(ccy);
  const absVal = Math.abs(num);

  let formattedNum: string;
  if (options?.compact && ccy === "VND" && absVal >= 1_000_000) {
    formattedNum = `${(absVal / 1_000_000).toFixed(2).replace(/\.00$/, "")}M`;
  } else {
    formattedNum = new Intl.NumberFormat("en-US", {
      minimumFractionDigits: isZeroDec ? 0 : 2,
      maximumFractionDigits: isZeroDec ? 0 : 2,
    }).format(isZeroDec ? Math.round(absVal) : absVal);
  }

  const sign = num < 0 ? "-" : options?.signed && num > 0 ? "+" : "";
  return `${sign}${currencySymbol(ccy)}${formattedNum}`;
}

/**
 * Convert an amount between JPY, VND, and USD using live FX rate `jpyToVnd` (default 168).
 */
export function convertCurrencyDisplay(
  amount: string | number,
  fromCcy: string,
  toCcy: string,
  jpyToVndRate: number = 168
): number {
  const val = toNumeric(amount);
  const src = fromCcy.toUpperCase();
  const dst = toCcy.toUpperCase();
  if (src === dst) return val;
  if (src === "JPY" && dst === "VND") return val * jpyToVndRate;
  if (src === "VND" && dst === "JPY") return val / jpyToVndRate;
  if (src === "USD" && dst === "JPY") return val * 150;
  if (src === "USD" && dst === "VND") return val * 150 * jpyToVndRate;
  if (src === "JPY" && dst === "USD") return val / 150;
  if (src === "VND" && dst === "USD") return val / (150 * jpyToVndRate);
  return val;
}

export function getLocalDateKey(isoDate: string | Date, timeZone?: string): string {
  const dt = isoDate instanceof Date ? isoDate : new Date(isoDate);
  if (Number.isNaN(dt.getTime())) {
    return typeof isoDate === "string" ? isoDate.slice(0, 10) : "";
  }
  try {
    return new Intl.DateTimeFormat("en-CA", {
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      ...(timeZone ? { timeZone } : {}),
    }).format(dt);
  } catch {
    const y = dt.getFullYear();
    const m = String(dt.getMonth() + 1).padStart(2, "0");
    const d = String(dt.getDate()).padStart(2, "0");
    return `${y}-${m}-${d}`;
  }
}

export function formatDateGroupHeader(isoDate: string, timeZone?: string): string {
  const dt = new Date(isoDate);
  const now = new Date();
  const dKey = getLocalDateKey(dt, timeZone);
  const todayKey = getLocalDateKey(now, timeZone);
  const yest = new Date(now.getTime() - 24 * 60 * 60 * 1000);
  const yestKey = getLocalDateKey(yest, timeZone);

  if (dKey === todayKey) return "TODAY";
  if (dKey === yestKey) return "YESTERDAY";

  try {
    return dt
      .toLocaleDateString("en-US", {
        weekday: "short",
        month: "short",
        day: "numeric",
        ...(timeZone ? { timeZone } : {}),
      })
      .toUpperCase();
  } catch {
    return dt
      .toLocaleDateString("en-US", {
        weekday: "short",
        month: "short",
        day: "numeric",
      })
      .toUpperCase();
  }
}

export function formatTimeShort(isoDate: string, timeZone?: string): string {
  const dt = new Date(isoDate);
  try {
    return dt.toLocaleTimeString("en-US", {
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
      ...(timeZone ? { timeZone } : {}),
    });
  } catch {
    return dt.toLocaleTimeString("en-US", {
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });
  }
}

export function formatChannelTag(channel: string): string {
  switch (channel) {
    case "email":
      return "EMAIL";
    case "batch_screenshot":
      return "SCREENSHOT";
    case "receipt_photo":
      return "RECEIPT";
    case "voice":
      return "VOICE";
    case "quick_text":
      return "TEXT";
    case "csv_pdf":
      return "CSV/PDF";
    case "reconciliation":
      return "RECONCILE";
    default:
      return channel.toUpperCase();
  }
}

export function formatCategoryName(slug: string | null | undefined): string {
  if (!slug) return "Uncategorized";
  const map: Record<string, string> = {
    food_dining: "Food & Dining",
    groceries: "Groceries",
    convenience_store: "Konbini",
    transport: "Transport",
    housing_rent: "Housing & Rent",
    utilities: "Utilities",
    shopping: "Shopping",
    health_medical: "Health",
    entertainment: "Entertainment",
    subscriptions: "Subscriptions",
    education: "Education",
    family_support: "Family Support",
    travel: "Travel",
    fees_fx: "FX & Fees",
    other_expense: "Other",
    salary: "Salary",
    freelance_bonus: "Bonus",
    refund_cashback: "Refund",
    other_income: "Income",
    internal_transfer: "Transfer",
    card_repayment: "Card Payment",
    balance_adjustment: "Balance Drift",
  };
  return map[slug] ?? slug.replace(/_/g, " ");
}
