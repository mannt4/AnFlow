"use client";

import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import type { CategoryItem } from "./types";

export type Lang = "vi" | "en";

const STORAGE_LANG_KEY = "anflow_lang_v1";

/**
 * Fallback localized category map aligned 1:1 with backend seeded DEFAULT_CATEGORIES.
 * Always prefer backend CategoryItem.name_vi / name_en when `categories` are loaded.
 */
export const FALLBACK_CATEGORIES: Record<string, { vi: string; en: string }> = {
  food_dining: { vi: "Ăn uống", en: "Food & Dining" },
  groceries: { vi: "Đi chợ & Siêu thị", en: "Groceries" },
  convenience_store: { vi: "Cửa hàng tiện lợi", en: "Convenience Store" },
  transport: { vi: "Di chuyển & Tàu xe", en: "Transport & Transit" },
  housing_rent: { vi: "Nhà ở & Tiền thuê", en: "Housing & Rent" },
  utilities: { vi: "Điện nước & Viễn thông", en: "Utilities & Telecom" },
  shopping: { vi: "Mua sắm", en: "Shopping" },
  health_medical: { vi: "Sức khỏe & Y tế", en: "Health & Medical" },
  entertainment: { vi: "Giải trí", en: "Entertainment" },
  subscriptions: { vi: "Gói đăng ký", en: "Subscriptions" },
  education: { vi: "Giáo dục", en: "Education" },
  family_support: { vi: "Gửi gia đình", en: "Family Support" },
  travel: { vi: "Du lịch", en: "Travel" },
  fees_fx: { vi: "Phí ngân hàng & FX", en: "Bank & FX Fees" },
  other_expense: { vi: "Khác", en: "Other" },
  salary: { vi: "Lương", en: "Salary" },
  freelance_bonus: { vi: "Thưởng & Thu nhập thêm", en: "Bonus & Side Income" },
  refund_cashback: { vi: "Hoàn tiền", en: "Refund & Cashback" },
  other_income: { vi: "Thu nhập khác", en: "Other Income" },
  internal_transfer: { vi: "Chuyển khoản nội bộ", en: "Internal Transfer" },
  card_repayment: { vi: "Thanh toán thẻ tín dụng", en: "Credit Card Payment" },
  investment_savings: { vi: "Đầu tư & Tiết kiệm", en: "Investments & Savings" },
  ewallet_topup: { vi: "Nạp ví & Thẻ tàu", en: "E-Wallet & Transit Top-up" },
  p2p_settlement: { vi: "Chia tiền & Bạn bè", en: "Split Bill & P2P" },
  balance_adjustment: { vi: "Điều chỉnh số dư", en: "Balance Adjustment" },
};

/**
 * Resolve localized category display name from backend `CategoryItem` list (preferred)
 * or fallback dictionary, supporting both slug (`health_medical`) and English name (`Health & Medical`).
 */
export function resolveCategoryLabel(
  slugOrName: string | null | undefined,
  lang: Lang,
  categories?: CategoryItem[]
): string {
  if (!slugOrName) {
    return lang === "vi" ? "Chưa phân loại" : "Uncategorized";
  }

  const trimmed = slugOrName.trim();
  const lower = trimmed.toLowerCase();

  if (categories && categories.length > 0) {
    const match = categories.find(
      (c) =>
        c.slug.toLowerCase() === lower ||
        c.name_en.toLowerCase() === lower ||
        c.name_vi.toLowerCase() === lower
    );
    if (match) {
      if (match.slug === "balance_adjustment") {
        return lang === "vi" ? "Điều chỉnh số dư" : "Balance Adjustment";
      }
      return lang === "vi" ? match.name_vi : match.name_en;
    }
  }

  const direct = FALLBACK_CATEGORIES[lower];
  if (direct) return direct[lang];

  for (const entry of Object.values(FALLBACK_CATEGORIES)) {
    if (entry.en.toLowerCase() === lower || entry.vi.toLowerCase() === lower) {
      return entry[lang];
    }
  }

  return trimmed.replace(/_/g, " ");
}

/**
 * Localize adjustment merchant strings so internal phrases like "Unlogged Cash / Drift"
 * never surface directly to everyday end-users.
 */
export function localizeMerchantName(
  rawMerchant: string | null | undefined,
  txType: string,
  lang: Lang
): string {
  const text = (rawMerchant || "").trim();
  if (!text) return lang === "vi" ? "Giao dịch" : "Transaction";
  if (
    txType === "adjustment" &&
    /^unlogged cash\s*\/\s*drift/i.test(text)
  ) {
    const paren = text.match(/\(([^)]+)\)/);
    if (paren && paren[1]) {
      return lang === "vi"
        ? `Điều chỉnh số dư (${paren[1]})`
        : `Balance update (${paren[1]})`;
    }
    return lang === "vi" ? "Điều chỉnh số dư" : "Balance update";
  }
  return text;
}

export function localizeAccountType(accountType: string, lang: Lang): string {
  switch (accountType.toLowerCase()) {
    case "bank":
      return lang === "vi" ? "Ngân hàng" : "Bank";
    case "e_wallet":
      return lang === "vi" ? "Ví điện tử" : "E-wallet";
    case "credit_card":
      return lang === "vi" ? "Thẻ tín dụng" : "Credit card";
    case "cash":
      return lang === "vi" ? "Tiền mặt" : "Cash";
    default:
      return accountType.replace(/_/g, " ");
  }
}

export function localizeUsageMode(usageMode: string | undefined, lang: Lang): string {
  switch ((usageMode || "daily").toLowerCase()) {
    case "occasional_trip":
      return lang === "vi" ? "Khi về VN / Du lịch" : "Trips / Occasional";
    case "savings_investment":
      return lang === "vi" ? "Đầu tư / Tích lũy" : "Savings & Investing";
    default:
      return lang === "vi" ? "Hàng ngày" : "Daily";
  }
}

export function localizeTxType(txType: string, lang: Lang): string {
  switch (txType.toLowerCase()) {
    case "expense":
      return lang === "vi" ? "Chi tiêu" : "Expense";
    case "income":
      return lang === "vi" ? "Thu nhập" : "Income";
    case "transfer":
      return lang === "vi" ? "Chuyển khoản" : "Transfer";
    case "refund":
      return lang === "vi" ? "Hoàn tiền" : "Refund";
    case "adjustment":
      return lang === "vi" ? "Điều chỉnh số dư" : "Balance update";
    default:
      return txType;
  }
}

export function localizeCadence(cadence: string, lang: Lang): string {
  switch (cadence.toLowerCase()) {
    case "monthly":
      return lang === "vi" ? "Hàng tháng" : "Monthly";
    case "weekly":
      return lang === "vi" ? "Hàng tuần" : "Weekly";
    case "yearly":
      return lang === "vi" ? "Hàng năm" : "Yearly";
    default:
      return cadence;
  }
}

/**
 * Infer query locale from the text typed by the user, falling back to UI `lang`
 * when the text is language-neutral (e.g., "Netflix?", "JPY vs VND").
 */
export function inferQuestionLocale(question: string, uiLang: Lang): "vi" | "en" | "ja" {
  if (
    /[ăâđêôơưàáạảãầấậẩẫằắặẳẵèéẹẻẽềếệểễìíịỉĩòóọỏõồốộổỗờớợởỡùúụủũừứựửữỳýỵỷỹ]/i.test(
      question
    )
  ) {
    return "vi";
  }
  if (/[\u3040-\u309f\u30a0-\u30ff]/.test(question)) {
    return "ja";
  }
  const lower = question.toLowerCase();
  if (
    /\b(bao nhieu|thang nay|hom nay|chi tieu|an toan|dinh ky|bat thuong)\b/.test(lower)
  ) {
    return "vi";
  }
  if (
    /\b(how much|what is|show my|compare|spending|safe to spend|recurring|subscriptions|unusual|anomalies|top merchant|list my)\b/.test(
      lower
    )
  ) {
    return "en";
  }
  return uiLang;
}

interface I18nContextValue {
  lang: Lang;
  setLang: (next: Lang) => void;
  toggleLang: () => void;
  pick: <T>(vi: T, en: T) => T;
}

const I18nContext = createContext<I18nContextValue>({
  lang: "vi",
  setLang: () => undefined,
  toggleLang: () => undefined,
  pick: <T,>(vi: T) => vi,
});

export function I18nProvider({ children }: { children: React.ReactNode }) {
  const [lang, setLangState] = useState<Lang>("vi");

  useEffect(() => {
    try {
      const saved = window.localStorage.getItem(STORAGE_LANG_KEY);
      if (saved === "vi" || saved === "en") {
        setLangState(saved);
        document.documentElement.lang = saved;
      } else {
        document.documentElement.lang = "vi";
      }
    } catch {
      // ignore storage errors
    }
  }, []);

  const setLang = useCallback((next: Lang) => {
    setLangState(next);
    try {
      window.localStorage.setItem(STORAGE_LANG_KEY, next);
      document.documentElement.lang = next;
    } catch {
      // ignore storage errors
    }
  }, []);

  const toggleLang = useCallback(() => {
    setLangState((prev) => {
      const next: Lang = prev === "vi" ? "en" : "vi";
      try {
        window.localStorage.setItem(STORAGE_LANG_KEY, next);
        document.documentElement.lang = next;
      } catch {
        // ignore storage errors
      }
      return next;
    });
  }, []);

  const pick = useCallback(
    <T,>(vi: T, en: T): T => (lang === "vi" ? vi : en),
    [lang]
  );

  const value = useMemo(
    () => ({ lang, setLang, toggleLang, pick }),
    [lang, setLang, toggleLang, pick]
  );

  return React.createElement(I18nContext.Provider, { value }, children);
}

export function useI18n(): I18nContextValue {
  return useContext(I18nContext);
}
