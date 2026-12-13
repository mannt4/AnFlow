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

export function formatDateGroupHeader(
  isoDate: string,
  timeZone?: string,
  lang: "vi" | "en" = "vi"
): string {
  const dt = new Date(isoDate);
  const now = new Date();
  const dKey = getLocalDateKey(dt, timeZone);
  const todayKey = getLocalDateKey(now, timeZone);
  const yest = new Date(now.getTime() - 24 * 60 * 60 * 1000);
  const yestKey = getLocalDateKey(yest, timeZone);

  if (dKey === todayKey) return lang === "vi" ? "HÔM NAY" : "TODAY";
  if (dKey === yestKey) return lang === "vi" ? "HÔM QUA" : "YESTERDAY";

  const locale = lang === "vi" ? "vi-VN" : "en-US";
  const opts: Intl.DateTimeFormatOptions =
    lang === "vi"
      ? { weekday: "short", day: "numeric", month: "numeric" }
      : { weekday: "short", month: "short", day: "numeric" };

  try {
    return dt
      .toLocaleDateString(locale, {
        ...opts,
        ...(timeZone ? { timeZone } : {}),
      })
      .toUpperCase();
  } catch {
    return dt.toLocaleDateString(locale, opts).toUpperCase();
  }
}

export function formatShortDate(
  isoDate: string,
  timeZone?: string,
  lang: "vi" | "en" = "vi"
): string {
  const dt = new Date(isoDate);
  const locale = lang === "vi" ? "vi-VN" : "en-US";
  const opts: Intl.DateTimeFormatOptions =
    lang === "vi"
      ? { day: "2-digit", month: "2-digit" }
      : { month: "short", day: "numeric" };
  try {
    return dt.toLocaleDateString(locale, {
      ...opts,
      ...(timeZone ? { timeZone } : {}),
    });
  } catch {
    return dt.toLocaleDateString(locale, opts);
  }
}

export function formatDateTimeReadable(
  isoDate: string,
  timeZone?: string,
  lang: "vi" | "en" = "vi"
): string {
  const dt = new Date(isoDate);
  const locale = lang === "vi" ? "vi-VN" : "en-US";
  try {
    return dt.toLocaleString(locale, {
      dateStyle: "medium",
      timeStyle: "short",
      ...(timeZone ? { timeZone } : {}),
    });
  } catch {
    return dt.toLocaleString(locale, {
      dateStyle: "medium",
      timeStyle: "short",
    });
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

export function formatChannelTag(channel: string, lang: "vi" | "en" = "vi"): string {
  if (lang === "vi") {
    switch (channel) {
      case "email":
        return "Email";
      case "batch_screenshot":
        return "Ảnh chụp";
      case "receipt_photo":
        return "Hóa đơn";
      case "voice":
        return "Giọng nói";
      case "quick_text":
        return "Ghi nhanh";
      case "csv_pdf":
        return "Sao kê";
      case "reconciliation":
        return "Cập nhật số dư";
      default:
        return channel;
    }
  }
  switch (channel) {
    case "email":
      return "Email";
    case "batch_screenshot":
      return "Screenshot";
    case "receipt_photo":
      return "Receipt";
    case "voice":
      return "Voice";
    case "quick_text":
      return "Quick note";
    case "csv_pdf":
      return "Statement";
    case "reconciliation":
      return "Balance update";
    default:
      return channel;
  }
}

export function formatCategoryName(
  slug: string | null | undefined,
  lang: "vi" | "en" = "en"
): string {
  if (!slug) return lang === "vi" ? "Chưa phân loại" : "Uncategorized";
  const viMap: Record<string, string> = {
    food_dining: "Ăn uống",
    groceries: "Đi chợ & Siêu thị",
    convenience_store: "Cửa hàng tiện lợi",
    transport: "Di chuyển & Tàu xe",
    housing_rent: "Nhà ở & Tiền thuê",
    utilities: "Điện nước & Viễn thông",
    shopping: "Mua sắm",
    health_medical: "Sức khỏe & Y tế",
    entertainment: "Giải trí",
    subscriptions: "Gói đăng ký",
    education: "Giáo dục",
    family_support: "Gửi gia đình",
    travel: "Du lịch",
    fees_fx: "Phí ngân hàng & FX",
    other_expense: "Khác",
    salary: "Lương",
    freelance_bonus: "Thưởng & Thu nhập thêm",
    refund_cashback: "Hoàn tiền",
    other_income: "Thu nhập khác",
    internal_transfer: "Chuyển khoản nội bộ",
    card_repayment: "Thanh toán thẻ tín dụng",
    balance_adjustment: "Điều chỉnh số dư",
    investment_savings: "Đầu tư & Tiết kiệm",
    ewallet_topup: "Nạp ví điện tử",
    p2p_settlement: "Chuyển khoản bạn bè",
  };
  const enMap: Record<string, string> = {
    food_dining: "Food & Dining",
    groceries: "Groceries",
    convenience_store: "Convenience Store",
    transport: "Transport & Transit",
    housing_rent: "Housing & Rent",
    utilities: "Utilities & Telecom",
    shopping: "Shopping",
    health_medical: "Health & Medical",
    entertainment: "Entertainment",
    subscriptions: "Subscriptions",
    education: "Education",
    family_support: "Family Support",
    travel: "Travel",
    fees_fx: "Bank & FX Fees",
    other_expense: "Other",
    salary: "Salary",
    freelance_bonus: "Bonus & Side Income",
    refund_cashback: "Refund & Cashback",
    other_income: "Other Income",
    internal_transfer: "Internal Transfer",
    card_repayment: "Credit Card Payment",
    balance_adjustment: "Balance Adjustment",
    investment_savings: "Investment & Savings",
    ewallet_topup: "E-wallet Top-up",
    p2p_settlement: "P2P Settlement",
  };
  const key = slug.trim().toLowerCase();
  return (lang === "vi" ? viMap[key] : enMap[key]) ?? slug.replace(/_/g, " ");
}
