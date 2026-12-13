"use client";

import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  ArrowLeft,
  ArrowRight,
  Check,
  CreditCard,
  FileSpreadsheet,
  Globe,
  Image as ImageIcon,
  Layers,
  Loader2,
  Mail,
  Mic,
  Plane,
  Plus,
  Scale,
  ShieldCheck,
  Sparkles,
  Square,
  Train,
  TrendingUp,
  Upload,
  Wallet,
  X,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import {
  ApiError,
  analyzeOnboarding,
  completeOnboarding,
  importStagedFromGuest,
  loginDevUser,
} from "@/lib/api";
import { convertCurrencyDisplay, formatMoney, toNumeric } from "@/lib/format";
import { localizeAccountType, localizeUsageMode, useI18n } from "@/lib/i18n";
import type {
  AccountUsageMode,
  AuthTokenResponse,
  ClarificationAnswerInput,
  LivingContext,
  OnboardingAccountInput,
  OnboardingAnalysisResponse,
  OnboardingClarificationQuestion,
  OnboardingObligationInput,
  OnboardingResponse,
  SavingsPresetKey,
  TransitIcMode,
  UserProfile,
} from "@/lib/types";
import { cn } from "@/lib/utils";

type StepNumber = 1 | 2 | 3;
type PrimaryCurrency = "JPY" | "VND";
type AccountKind = "bank" | "credit_card" | "e_wallet" | "cash";

interface EditableWallet {
  id: string;
  name: string;
  institution: string;
  accountType: AccountKind;
  usageMode: AccountUsageMode;
  currency: string;
  balanceRaw: string;
}

interface EditableObligation {
  id: string;
  name: string;
  merchantPattern: string;
  amountRaw: string;
  currency: string;
  dueDay: number;
  enabled: boolean;
  sourceQuestionId?: string;
}

interface InstitutionChipDef {
  id: string;
  labelVi: string;
  labelEn: string;
  value: string;
  group: "jp" | "vn";
}

interface WalletQuickPreset {
  id: string;
  labelVi: string;
  labelEn: string;
  institution: string;
  accountType: AccountKind;
  usageMode: AccountUsageMode;
  currency: string;
}

const MAX_FILES = 15;
const MAX_FILE_BYTES = 10 * 1024 * 1024; // 10 MB / file
const MAX_TOTAL_BYTES = 35 * 1024 * 1024; // 35 MB / request
const ACCEPTED_FILE_TYPES =
  "image/*,.csv,.xlsx,.xls,.pdf,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,application/vnd.ms-excel,application/pdf";

const LIVING_CONTEXT_OPTIONS: Array<{
  key: LivingContext;
  labelVi: string;
  labelEn: string;
  subVi: string;
  subEn: string;
}> = [
  {
    key: "jp",
    labelVi: "Sống tại Nhật",
    labelEn: "Living in Japan",
    subVi: "JPY ¥ · Tokyo",
    subEn: "JPY ¥ · Tokyo",
  },
  {
    key: "jp_vn_bridge",
    labelVi: "Ở Nhật & Có TK ở VN",
    labelEn: "Japan + VN Accounts",
    subVi: "JPY ¥ + VND ₫",
    subEn: "JPY ¥ + VND ₫",
  },
  {
    key: "vn",
    labelVi: "Sống tại Việt Nam",
    labelEn: "Living in Vietnam",
    subVi: "VND ₫ · VN",
    subEn: "VND ₫ · VN",
  },
];

const JP_INSTITUTION_CHIPS: InstitutionChipDef[] = [
  { id: "mufg", labelVi: "MUFG", labelEn: "MUFG", value: "MUFG", group: "jp" },
  { id: "smbc", labelVi: "SMBC", labelEn: "SMBC", value: "SMBC", group: "jp" },
  { id: "yucho", labelVi: "Yucho", labelEn: "Yucho", value: "Yucho", group: "jp" },
  { id: "paypay", labelVi: "PayPay", labelEn: "PayPay", value: "PayPay", group: "jp" },
  { id: "paypay_card", labelVi: "PayPay Card", labelEn: "PayPay Card", value: "PayPay Card", group: "jp" },
  { id: "rakuten_card", labelVi: "Rakuten Card", labelEn: "Rakuten Card", value: "Rakuten Card", group: "jp" },
  { id: "pasmo", labelVi: "PASMO", labelEn: "PASMO", value: "PASMO", group: "jp" },
  { id: "suica", labelVi: "Suica", labelEn: "Suica", value: "Suica", group: "jp" },
  { id: "nisa", labelVi: "NISA / Chứng khoán", labelEn: "NISA / Securities", value: "Rakuten Securities", group: "jp" },
  { id: "remit", labelVi: "DCOM / Wise", labelEn: "DCOM / Wise", value: "DCOM", group: "jp" },
];

const VN_INSTITUTION_CHIPS: InstitutionChipDef[] = [
  { id: "vcb", labelVi: "VCB", labelEn: "VCB", value: "VCB", group: "vn" },
  { id: "tcb", labelVi: "Techcombank", labelEn: "Techcombank", value: "Techcombank", group: "vn" },
  { id: "tpbank", labelVi: "TPBank", labelEn: "TPBank", value: "TPBank", group: "vn" },
  { id: "mb", labelVi: "MB Bank", labelEn: "MB Bank", value: "MB Bank", group: "vn" },
  { id: "acb", labelVi: "ACB", labelEn: "ACB", value: "ACB", group: "vn" },
  { id: "agribank", labelVi: "Agribank", labelEn: "Agribank", value: "Agribank", group: "vn" },
  { id: "momo", labelVi: "MoMo", labelEn: "MoMo", value: "MoMo", group: "vn" },
  { id: "zalopay", labelVi: "ZaloPay", labelEn: "ZaloPay", value: "ZaloPay", group: "vn" },
  { id: "cash", labelVi: "Tiền mặt", labelEn: "Cash", value: "Cash", group: "vn" },
];

const STARTER_BIOS_BY_CONTEXT: Record<LivingContext, Array<{ vi: string; en: string }>> = {
  jp: [
    {
      vi: "Lương ngày 25 khoảng 30 man · nhà 7.5 man · dùng MUFG, PayPay, PASMO",
      en: "Payday 25th around 300,000 JPY · rent 75,000 JPY · use MUFG, PayPay, PASMO",
    },
    {
      vi: "Sống ở Tokyo · dùng MUFG, PayPay Card · tiêu ăn uống tầm 4 man/tháng",
      en: "Living in Tokyo · use MUFG, PayPay Card · dining around 40,000 JPY/mo",
    },
  ],
  jp_vn_bridge: [
    {
      vi: "Ở Tokyo · lương ngày 25 khoảng 32 man · nhà 7 man · gửi mẹ 5 man · có TPBank khi về VN",
      en: "In Tokyo · payday 25th around 320,000 JPY · rent 70,000 JPY · send family 50,000 JPY · TPBank for VN trips",
    },
    {
      vi: "Ở Nhật · lương 35 man · trích NISA 10 man/tháng · dùng MUFG, PayPay và VCB",
      en: "In Japan · income 350,000 JPY · NISA 100,000 JPY/mo · use MUFG, PayPay and VCB",
    },
  ],
  vn: [
    {
      vi: "Lương mùng 5 khoảng 20 triệu · tiền nhà 4.5 triệu · dùng VCB và MoMo",
      en: "Payday 5th around 20M VND · rent 4.5M VND · use VCB and MoMo",
    },
    {
      vi: "Ở Sài Gòn · dùng Techcombank, MoMo · ăn uống khoảng 5 triệu/tháng",
      en: "In Saigon · use Techcombank, MoMo · dining around 5M VND/mo",
    },
  ],
};

const QUICK_WALLET_PRESETS: WalletQuickPreset[] = [
  { id: "mufg", labelVi: "MUFG", labelEn: "MUFG", institution: "MUFG", accountType: "bank", usageMode: "daily", currency: "JPY" },
  { id: "paypay", labelVi: "PayPay", labelEn: "PayPay", institution: "PayPay", accountType: "e_wallet", usageMode: "daily", currency: "JPY" },
  { id: "paypay_card", labelVi: "PayPay Card", labelEn: "PayPay Card", institution: "PayPay Card", accountType: "credit_card", usageMode: "daily", currency: "JPY" },
  { id: "pasmo", labelVi: "PASMO", labelEn: "PASMO", institution: "PASMO", accountType: "e_wallet", usageMode: "daily", currency: "JPY" },
  { id: "vcb", labelVi: "VCB", labelEn: "VCB", institution: "VCB", accountType: "bank", usageMode: "daily", currency: "VND" },
  { id: "tpbank", labelVi: "TPBank", labelEn: "TPBank", institution: "TPBank", accountType: "bank", usageMode: "occasional_trip", currency: "VND" },
  { id: "momo", labelVi: "MoMo", labelEn: "MoMo", institution: "MoMo", accountType: "e_wallet", usageMode: "daily", currency: "VND" },
  { id: "cash", labelVi: "Tiền mặt", labelEn: "Cash", institution: "Cash", accountType: "cash", usageMode: "daily", currency: "BASE" },
];

function parseNumericInput(raw: string): number {
  const cleaned = raw.replace(/[^\d.]/g, "");
  if (!cleaned) return 0;
  const val = Number.parseFloat(cleaned);
  return Number.isFinite(val) && val >= 0 ? val : 0;
}

function roundNiceTarget(amount: number, ccy: PrimaryCurrency): number {
  if (amount <= 0) return 0;
  const step = ccy === "VND" ? (amount >= 500_000 ? 100_000 : 50_000) : amount >= 5_000 ? 1_000 : 500;
  return Math.round(amount / step) * step;
}

function formatInputInitial(val: number): string {
  if (!Number.isFinite(val) || val <= 0) return "";
  return String(Math.round(val));
}

function formatFileSize(bytes: number): string {
  if (bytes >= 1024 * 1024) {
    return `${(bytes / (1024 * 1024)).toFixed(1)}MB`;
  }
  return `${Math.max(1, Math.round(bytes / 1024))}KB`;
}

function inferAudioFilename(mimeType: string): string {
  const lower = (mimeType || "").toLowerCase();
  if (lower.includes("webm")) return "bio-voice.webm";
  if (lower.includes("mp4") || lower.includes("m4a") || lower.includes("aac")) return "bio-voice.mp4";
  if (lower.includes("ogg")) return "bio-voice.ogg";
  return "bio-voice.wav";
}

function cycleWalletCurrency(current: string): string {
  const up = current.toUpperCase();
  if (up === "JPY") return "VND";
  if (up === "VND") return "USD";
  if (up === "USD") return "JPY";
  return "JPY";
}

function cycleUsageMode(current: AccountUsageMode): AccountUsageMode {
  if (current === "daily") return "occasional_trip";
  if (current === "occasional_trip") return "savings_investment";
  return "daily";
}

function computeDaysRemainingForCycle(cycleStartDay: number, timezone: string): number {
  try {
    const parts = new Intl.DateTimeFormat("en-CA", {
      timeZone: timezone,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    }).formatToParts(new Date());
    const year = Number(parts.find((p) => p.type === "year")?.value ?? 2026);
    const month = Number(parts.find((p) => p.type === "month")?.value ?? 1);
    const day = Number(parts.find((p) => p.type === "day")?.value ?? 1);
    const startDay = Math.max(1, Math.min(28, cycleStartDay));
    const todayDate = new Date(Date.UTC(year, month - 1, day));
    let nextStart: Date;
    if (startDay === 1) {
      nextStart = new Date(Date.UTC(year, month, 1));
    } else if (day >= startDay) {
      nextStart = new Date(Date.UTC(year, month, startDay));
    } else {
      nextStart = new Date(Date.UTC(year, month - 1, startDay));
    }
    const diffDays = Math.round((nextStart.getTime() - todayDate.getTime()) / (24 * 60 * 60 * 1000));
    return Math.max(1, diffDays);
  } catch {
    return 30;
  }
}

function validateAndMergeFiles(
  existing: File[],
  incoming: File[],
  pick: <T>(vi: T, en: T) => T
): { nextFiles: File[]; notices: string[] } {
  const notices: string[] = [];
  const nextFiles = [...existing];
  let runningBytes = existing.reduce((sum, f) => sum + f.size, 0);

  const oversizedNames: string[] = [];
  const duplicateNames: string[] = [];
  let overflowCount = 0;
  let totalCapCount = 0;

  for (const f of incoming) {
    if (f.size > MAX_FILE_BYTES) {
      oversizedNames.push(f.name);
      continue;
    }
    const isDup = nextFiles.some((cur) => cur.name === f.name && cur.size === f.size);
    if (isDup) {
      duplicateNames.push(f.name);
      continue;
    }
    if (nextFiles.length >= MAX_FILES) {
      overflowCount += 1;
      continue;
    }
    if (runningBytes + f.size > MAX_TOTAL_BYTES) {
      totalCapCount += 1;
      continue;
    }
    nextFiles.push(f);
    runningBytes += f.size;
  }

  if (oversizedNames.length > 0) {
    notices.push(
      pick(
        `Đã bỏ qua ${oversizedNames.length} tệp vượt giới hạn 10MB: ${oversizedNames.slice(0, 2).join(", ")}${oversizedNames.length > 2 ? "..." : ""}.`,
        `Skipped ${oversizedNames.length} file(s) over the 10MB limit: ${oversizedNames.slice(0, 2).join(", ")}${oversizedNames.length > 2 ? "..." : ""}.`
      )
    );
  }
  if (duplicateNames.length > 0) {
    notices.push(
      pick(
        `Đã bỏ qua ${duplicateNames.length} tệp bị trùng tên & dung lượng.`,
        `Skipped ${duplicateNames.length} duplicate file(s) already in the list.`
      )
    );
  }
  if (overflowCount > 0) {
    notices.push(
      pick(
        `Tối đa ${MAX_FILES} tệp mỗi lượt — ${overflowCount} tệp thừa chưa được thêm. Bạn có thể bấm "+ Tải gộp thêm" ở bước tổng quan nhé!`,
        `Up to ${MAX_FILES} files per upload — ${overflowCount} extra file(s) were not added. You can merge more in the next step.`
      )
    );
  }
  if (totalCapCount > 0) {
    notices.push(
      pick(
        `Tổng dung lượng vượt 35MB/lượt — ${totalCapCount} tệp chưa được thêm. Hãy tải gộp thêm ở đợt sau nhé.`,
        `Total upload exceeded 35MB — ${totalCapCount} file(s) were skipped. You can merge them in a second wave.`
      )
    );
  }

  return { nextFiles, notices };
}

export interface QuickOnboardingCardProps {
  token: string;
  user: UserProfile;
  initialBaseCurrency: string;
  jpyToVndRate: number;
  onCompleted: (res: OnboardingResponse) => void;
  onSwitchExistingAccount: (auth: AuthTokenResponse, importedCount: number) => void;
  onToast: (text: string, tone?: "safe" | "neutral" | "warn") => void;
}

export function QuickOnboardingCard({
  token,
  user,
  initialBaseCurrency,
  jpyToVndRate,
  onCompleted,
  onSwitchExistingAccount,
  onToast,
}: QuickOnboardingCardProps) {
  const { lang, pick } = useI18n();
  const isGuest = Boolean(user.settings_json?.is_guest);
  const normalizedInitial: PrimaryCurrency =
    initialBaseCurrency.toUpperCase() === "VND" ? "VND" : "JPY";

  // Step & Nhịp 1 Context-First State
  const [step, setStep] = useState<StepNumber>(1);
  const [livingContext, setLivingContext] = useState<LivingContext>(
    normalizedInitial === "VND" ? "vn" : "jp_vn_bridge"
  );
  const [selectedInstitutions, setSelectedInstitutions] = useState<string[]>([]);
  const [transitSimpleMode, setTransitSimpleMode] = useState<boolean>(true);
  const [selectedFiles, setSelectedFiles] = useState<File[]>([]);
  const [fileNotices, setFileNotices] = useState<string[]>([]);
  const [isDragging, setIsDragging] = useState(false);
  const [bioText, setBioText] = useState("");
  const [analyzing, setAnalyzing] = useState(false);
  const [mergingWave, setMergingWave] = useState(false);
  const [skipping, setSkipping] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // 10-second inline voice recorder state
  const [isRecording, setIsRecording] = useState(false);
  const [recordSec, setRecordSec] = useState(0);
  const [recordedAudio, setRecordedAudio] = useState<Blob | null>(null);
  const [micNote, setMicNote] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const mergeFileInputRef = useRef<HTMLInputElement | null>(null);
  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null);

  // Nhịp 2 Clarifications & Nhịp 3 Living Paycheck Waterfall State
  const [analysis, setAnalysis] = useState<OnboardingAnalysisResponse | null>(null);
  const [clarificationSelections, setClarificationSelections] = useState<Record<string, string>>({});
  const [baseCurrency, setBaseCurrency] = useState<PrimaryCurrency>(normalizedInitial);
  const [timezone, setTimezone] = useState<string>(
    normalizedInitial === "VND" ? "Asia/Ho_Chi_Minh" : "Asia/Tokyo"
  );
  const [cycleStartDay, setCycleStartDay] = useState<number>(1);
  const [monthlyIncomeRaw, setMonthlyIncomeRaw] = useState<string>("");
  const [wallets, setWallets] = useState<EditableWallet[]>([]);
  const [obligations, setObligations] = useState<EditableObligation[]>([]);
  const [selectedPreset, setSelectedPreset] = useState<SavingsPresetKey | "custom">("balanced");
  const [customSavingsRaw, setCustomSavingsRaw] = useState<string>("");
  const [importHistory, setImportHistory] = useState<boolean>(true);
  const [claimEmail, setClaimEmail] = useState<string>("");

  // Duplicate email (409) inline switch recovery state
  const [conflictEmail, setConflictEmail] = useState<string | null>(null);
  const [transferOnSwitch, setTransferOnSwitch] = useState<boolean>(true);
  const [switchingAccount, setSwitchingAccount] = useState<boolean>(false);

  const stopRecordingResources = () => {
    if (timerRef.current) {
      clearInterval(timerRef.current);
      timerRef.current = null;
    }
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((t) => t.stop());
      streamRef.current = null;
    }
  };

  useEffect(() => {
    return () => {
      if (mediaRecorderRef.current && mediaRecorderRef.current.state !== "inactive") {
        try {
          mediaRecorderRef.current.stop();
        } catch {
          // ignore
        }
      }
      stopRecordingResources();
    };
  }, []);

  const hasTransitSelected = useMemo(
    () =>
      selectedInstitutions.some((inst) => {
        const l = inst.toLowerCase();
        return l === "pasmo" || l === "suica";
      }),
    [selectedInstitutions]
  );

  const visibleChips = useMemo(() => {
    if (livingContext === "jp") {
      return [...JP_INSTITUTION_CHIPS.filter((c) => c.id !== "remit"), VN_INSTITUTION_CHIPS[VN_INSTITUTION_CHIPS.length - 1]];
    }
    if (livingContext === "vn") {
      return VN_INSTITUTION_CHIPS;
    }
    return [
      ...JP_INSTITUTION_CHIPS,
      ...VN_INSTITUTION_CHIPS.filter((c) => ["vcb", "tcb", "tpbank", "mb", "momo"].includes(c.id)),
    ];
  }, [livingContext]);

  const toggleInstitution = (value: string) => {
    setError(null);
    setSelectedInstitutions((prev) =>
      prev.includes(value) ? prev.filter((item) => item !== value) : [...prev, value]
    );
  };

  const addFiles = (incoming: FileList | File[]) => {
    const arr = Array.from(incoming);
    if (arr.length === 0) return;
    setError(null);
    const { nextFiles, notices } = validateAndMergeFiles(selectedFiles, arr, pick);
    setSelectedFiles(nextFiles);
    setFileNotices(notices);
  };

  const removeFile = (idx: number) => {
    setSelectedFiles((prev) => prev.filter((_, i) => i !== idx));
    setFileNotices([]);
  };

  const toggleVoiceRecord = async () => {
    setMicNote(null);
    if (isRecording) {
      if (mediaRecorderRef.current && mediaRecorderRef.current.state !== "inactive") {
        mediaRecorderRef.current.stop();
      } else {
        stopRecordingResources();
        setIsRecording(false);
      }
      return;
    }

    if (
      typeof navigator === "undefined" ||
      !navigator.mediaDevices ||
      !navigator.mediaDevices.getUserMedia ||
      typeof MediaRecorder === "undefined"
    ) {
      setMicNote(
        pick(
          "Trình duyệt này chưa hỗ trợ ghi âm trực tiếp — bạn có thể chọn nhanh 1 mẫu chữ ở bên dưới.",
          "Microphone is unavailable in this browser — tap one of the quick templates below."
        )
      );
      return;
    }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      streamRef.current = stream;
      chunksRef.current = [];
      const mimeType = MediaRecorder.isTypeSupported("audio/webm")
        ? "audio/webm"
        : MediaRecorder.isTypeSupported("audio/mp4")
          ? "audio/mp4"
          : "";
      const recorder = mimeType
        ? new MediaRecorder(stream, { mimeType })
        : new MediaRecorder(stream);

      recorder.ondataavailable = (evt) => {
        if (evt.data.size > 0) chunksRef.current.push(evt.data);
      };
      recorder.onstop = () => {
        const resolvedMime = mimeType || recorder.mimeType || "audio/webm";
        const blob = new Blob(chunksRef.current, { type: resolvedMime });
        if (blob.size > 0) setRecordedAudio(blob);
        setIsRecording(false);
        stopRecordingResources();
      };

      mediaRecorderRef.current = recorder;
      recorder.start();
      setRecordedAudio(null);
      setRecordSec(0);
      setIsRecording(true);

      const startedAt = Date.now();
      timerRef.current = setInterval(() => {
        const sec = Math.floor((Date.now() - startedAt) / 1000);
        if (sec >= 10) {
          setRecordSec(10);
          if (mediaRecorderRef.current && mediaRecorderRef.current.state !== "inactive") {
            mediaRecorderRef.current.stop();
          }
        } else {
          setRecordSec(sec);
        }
      }, 250);
    } catch {
      stopRecordingResources();
      setIsRecording(false);
      setMicNote(
        pick(
          "Chưa có quyền micro — bạn có thể gõ hoặc chạm chọn 1 mẫu bên dưới nhé.",
          "Microphone access denied — type or tap one of the quick templates below."
        )
      );
    }
  };

  const hydrateFromAnalysis = (
    res: OnboardingAnalysisResponse,
    existingAnswers?: Record<string, string>
  ) => {
    setAnalysis(res);
    setBaseCurrency(res.primary_currency);
    setTimezone(res.timezone);
    setCycleStartDay(res.cycle_start_day);
    setMonthlyIncomeRaw(
      res.monthly_income ? formatInputInitial(toNumeric(res.monthly_income)) : ""
    );

    const questions = res.clarification_questions ?? [];
    const nextSelections: Record<string, string> = {};
    for (const q of questions) {
      const prevChoice = existingAnswers?.[q.id];
      const fallbackChoice =
        q.default_option ??
        q.options.find((o) => o.recommended)?.value ??
        q.options[0]?.value ??
        "";
      nextSelections[q.id] = prevChoice || fallbackChoice;
    }
    setClarificationSelections(nextSelections);

    setWallets(
      res.detected_accounts.map((a, idx) => ({
        id: `acct-${idx}-${a.institution.toLowerCase().replace(/\s+/g, "-")}-${a.currency}`,
        name: a.name,
        institution: a.institution,
        accountType: a.account_type,
        usageMode: a.usage_mode ?? "daily",
        currency: a.currency.toUpperCase(),
        balanceRaw: a.balance ? formatInputInitial(toNumeric(a.balance)) : "",
      }))
    );

    setObligations(
      res.detected_obligations.map((ob, idx) => ({
        id: `ob-${idx}-${ob.merchant_pattern.toLowerCase().replace(/\s+/g, "-")}`,
        name: ob.name,
        merchantPattern: ob.merchant_pattern,
        amountRaw: formatInputInitial(toNumeric(ob.amount)),
        currency: ob.currency.toUpperCase(),
        dueDay: ob.due_day,
        enabled: ob.enabled,
      }))
    );

    setSelectedPreset(res.recommended_preset || "balanced");
    setCustomSavingsRaw("");
    setImportHistory(res.transactions_count > 0);
  };

  const applyClarificationAnswersToStep3 = (
    targetAnalysis: OnboardingAnalysisResponse,
    answersMap: Record<string, string>
  ) => {
    const questions = targetAnalysis.clarification_questions ?? [];
    if (questions.length === 0) return;

    // 1. Apply account usage mode choices
    setWallets((prev) =>
      prev.map((w) => {
        for (const q of questions) {
          if (q.kind !== "account_usage_mode" || !q.account_institution) continue;
          const ans = answersMap[q.id];
          if (
            ans &&
            (w.institution.toLowerCase() === q.account_institution.toLowerCase() ||
              w.name.toLowerCase() === q.account_institution.toLowerCase())
          ) {
            return {
              ...w,
              usageMode: ans === "occasional_trip" ? "occasional_trip" : "daily",
            };
          }
        }
        return w;
      })
    );

    // 2. Apply remittance purpose choices to obligations list (add for family_fixed, disable otherwise)
    setObligations((prev) => {
      let next = [...prev];
      for (const q of questions) {
        if (q.kind !== "remittance_purpose" || !q.merchant_pattern) continue;
        const ans = answersMap[q.id];
        const patUp = q.merchant_pattern.trim().toUpperCase();
        const matchIdx = next.findIndex(
          (ob) =>
            ob.sourceQuestionId === q.id ||
            ob.merchantPattern.trim().toUpperCase() === patUp ||
            ob.merchantPattern.trim().toUpperCase().includes(patUp)
        );
        if (ans === "family_fixed") {
          if (matchIdx >= 0) {
            next[matchIdx] = { ...next[matchIdx], enabled: true };
          } else if (q.amount && toNumeric(q.amount) > 0) {
            next.push({
              id: `ob-clar-${q.id}`,
              name: q.merchant_display || q.merchant_pattern,
              merchantPattern: patUp,
              amountRaw: formatInputInitial(toNumeric(q.amount)),
              currency: (q.currency || targetAnalysis.primary_currency).toUpperCase(),
              dueDay: 26,
              enabled: true,
              sourceQuestionId: q.id,
            });
          }
        } else if (ans === "self_transfer" || ans === "one_off_expense") {
          next = next.map((ob, idx) =>
            idx === matchIdx ? { ...ob, enabled: false } : ob
          );
        }
      }
      return next;
    });

    // 3. Apply income_payday_quick preset if user hasn't typed a custom income yet
    for (const q of questions) {
      if (q.kind !== "income_payday_quick") continue;
      const ans = answersMap[q.id];
      const opt = q.options.find((o) => o.value === ans);
      if (opt) {
        if (opt.suggested_income) {
          setMonthlyIncomeRaw(formatInputInitial(toNumeric(opt.suggested_income)));
        }
        if (opt.suggested_payday) {
          setCycleStartDay(opt.suggested_payday);
        }
      }
    }

    // 4. Calibrate default savings preset if investment answer toggles active savings
    const invQ = questions.find((q) => q.kind === "investment_recurring");
    if (invQ) {
      const invAns = answersMap[invQ.id];
      if (invAns === "recurring_savings") {
        setSelectedPreset("maintain_current");
      } else if (invAns === "one_off_transfer" && selectedPreset === "maintain_current") {
        setSelectedPreset("balanced");
      }
    }
  };

  const handleAnalyze = async () => {
    const canSubmit =
      selectedFiles.length > 0 ||
      bioText.trim().length > 0 ||
      recordedAudio !== null ||
      selectedInstitutions.length > 0;
    if (!canSubmit) {
      setError(
        pick(
          "Hãy chọn ngân hàng/ví bạn đang dùng, tải lên ảnh/sao kê hoặc kể nhanh 1 dòng nhé.",
          "Pick the wallets you use, upload screenshots/statements, or share a quick note."
        )
      );
      return;
    }

    setAnalyzing(true);
    setError(null);
    setConflictEmail(null);
    try {
      const transitMode: TransitIcMode = transitSimpleMode ? "topup_as_transport" : "itemized";
      const res = await analyzeOnboarding(token, {
        files: selectedFiles,
        audio: recordedAudio,
        audioFilename: recordedAudio ? inferAudioFilename(recordedAudio.type) : undefined,
        bio_text: bioText.trim() || undefined,
        lang,
        living_context: livingContext,
        selected_institutions: selectedInstitutions,
        transit_ic_mode: transitMode,
      });

      hydrateFromAnalysis(res);
      const questions = res.clarification_questions ?? [];
      if (questions.length > 0) {
        setStep(2);
      } else {
        setStep(3);
      }
    } catch (err) {
      const msg =
        err instanceof Error
          ? err.message
          : pick(
              "Không thể phân tích dữ liệu lúc này. Vui lòng thử lại.",
              "Could not analyze your input right now. Please try again."
            );
      setError(msg);
      onToast(msg, "warn");
    } finally {
      setAnalyzing(false);
    }
  };

  const handleMergeMoreFiles = async (incoming: FileList | File[]) => {
    if (!analysis) return;
    const rawList = Array.from(incoming);
    if (rawList.length === 0) return;

    const { nextFiles: validWaveFiles, notices } = validateAndMergeFiles([], rawList, pick);
    if (notices.length > 0) {
      onToast(notices[0], "warn");
    }
    if (validWaveFiles.length === 0) return;

    setMergingWave(true);
    setError(null);
    try {
      const prevCount = analysis.transactions_count;
      const prevQuestionIds = new Set((analysis.clarification_questions ?? []).map((q) => q.id));
      const transitMode: TransitIcMode = transitSimpleMode ? "topup_as_transport" : "itemized";
      const res = await analyzeOnboarding(token, {
        files: validWaveFiles,
        merge_analysis_id: analysis.analysis_id,
        living_context: livingContext,
        selected_institutions: selectedInstitutions,
        transit_ic_mode: transitMode,
        lang,
      });

      hydrateFromAnalysis(res, clarificationSelections);
      const addedTx = Math.max(0, res.transactions_count - prevCount);
      onToast(
        addedTx > 0
          ? pick(
              `Đã gộp thêm +${addedTx} giao dịch mới (${res.transactions_count} tổng cộng)`,
              `Merged +${addedTx} new transactions (${res.transactions_count} total)`
            )
          : pick(
              `Đã đọc & gộp thêm ${validWaveFiles.length} tệp (tự khử trùng lặp)`,
              `Merged ${validWaveFiles.length} file(s) with automatic deduplication`
            ),
        "safe"
      );

      const newQuestions = (res.clarification_questions ?? []).filter(
        (q) => !prevQuestionIds.has(q.id)
      );
      if (newQuestions.length > 0) {
        setStep(2);
      } else {
        applyClarificationAnswersToStep3(res, clarificationSelections);
      }
    } catch (err) {
      const msg =
        err instanceof Error
          ? err.message
          : pick("Không thể tải gộp thêm tệp lúc này.", "Could not merge additional files.");
      setError(msg);
      onToast(msg, "warn");
    } finally {
      setMergingWave(false);
    }
  };

  const handleSkipToEmpty = async () => {
    setSkipping(true);
    setError(null);
    try {
      const fallbackCcy: PrimaryCurrency = livingContext === "vn" ? "VND" : "JPY";
      const res = await completeOnboarding(token, {
        base_currency: fallbackCcy,
        timezone: fallbackCcy === "VND" ? "Asia/Ho_Chi_Minh" : "Asia/Tokyo",
        living_context: livingContext,
        cycle_start_day: 1,
        budget_mode: "liquid_balance",
        accounts: [],
        obligations: [],
        monthly_savings_target: "0",
        onboarding_completed: true,
      });
      onCompleted(res);
    } catch (err) {
      const msg =
        err instanceof Error
          ? err.message
          : pick("Không thể bỏ qua lúc này. Vui lòng thử lại.", "Could not skip right now.");
      setError(msg);
      onToast(msg, "warn");
    } finally {
      setSkipping(false);
    }
  };

  // Effective observed monthly savings (reacts instantaneously to Nhịp 2 investment answer!)
  const effectiveObservedSavings = useMemo(() => {
    const rawObs = toNumeric(analysis?.observed_monthly_savings_base);
    if (rawObs <= 0) return 0;
    const invQ = (analysis?.clarification_questions ?? []).find(
      (q) => q.kind === "investment_recurring"
    );
    if (invQ && clarificationSelections[invQ.id] === "one_off_transfer") {
      return 0;
    }
    const analysisCcy = analysis?.primary_currency ?? baseCurrency;
    return convertCurrencyDisplay(rawObs, analysisCcy, baseCurrency, jpyToVndRate);
  }, [analysis, clarificationSelections, baseCurrency, jpyToVndRate]);

  // Live 0ms deterministic Living Paycheck Waterfall math
  const livePlan = useMemo(() => {
    const incomeNum = parseNumericInput(monthlyIncomeRaw);
    const fixedTotalBase = obligations.reduce((sum, ob) => {
      if (!ob.enabled) return sum;
      const amt = parseNumericInput(ob.amountRaw);
      if (amt <= 0) return sum;
      return sum + convertCurrencyDisplay(amt, ob.currency, baseCurrency, jpyToVndRate);
    }, 0);

    const observedAuto = Math.max(0, Math.round(effectiveObservedSavings));
    const disposableBeforeAuto = Math.max(0, incomeNum - fixedTotalBase);
    const remainingAfterAuto = Math.max(0, disposableBeforeAuto - observedAuto);

    const hasActiveAutoSavings = observedAuto > 0;
    const computedPresets: Array<{
      key: SavingsPresetKey;
      labelVi: string;
      labelEn: string;
      recommended?: boolean;
      extraTarget: number;
      totalTarget: number;
      monthlySafe: number;
      dailySafe: number;
    }> = hasActiveAutoSavings
      ? [
          {
            key: "maintain_current",
            labelVi: "Duy trì mức hiện tại",
            labelEn: "Keep current pace",
            recommended: true,
            extraTarget: 0,
            totalTarget: observedAuto,
            monthlySafe: remainingAfterAuto,
            dailySafe: Math.round(remainingAfterAuto / 30),
          },
          ...([
            { key: "relaxed" as SavingsPresetKey, labelVi: "Tiết kiệm thêm nhẹ", labelEn: "Save a little extra", pct: 10 },
            { key: "balanced" as SavingsPresetKey, labelVi: "Tăng tốc thêm", labelEn: "Boost savings", pct: 20 },
          ].map((p) => {
            const extra = Math.min(
              remainingAfterAuto,
              roundNiceTarget((remainingAfterAuto * p.pct) / 100, baseCurrency)
            );
            const total = observedAuto + extra;
            const monthlySafe = Math.max(0, remainingAfterAuto - extra);
            return {
              key: p.key,
              labelVi: p.labelVi,
              labelEn: p.labelEn,
              extraTarget: extra,
              totalTarget: total,
              monthlySafe,
              dailySafe: Math.round(monthlySafe / 30),
            };
          })),
        ]
      : [
          { key: "relaxed" as SavingsPresetKey, labelVi: "Thoải mái", labelEn: "Relaxed", pct: 10 },
          { key: "balanced" as SavingsPresetKey, labelVi: "Cân bằng", labelEn: "Balanced", pct: 20, recommended: true },
          { key: "ambitious" as SavingsPresetKey, labelVi: "Tiết kiệm mạnh", labelEn: "Ambitious", pct: 30 },
        ].map((p) => {
          const target = Math.min(
            disposableBeforeAuto,
            roundNiceTarget((disposableBeforeAuto * p.pct) / 100, baseCurrency)
          );
          const monthlySafe = Math.max(0, disposableBeforeAuto - target);
          return {
            key: p.key,
            labelVi: p.labelVi,
            labelEn: p.labelEn,
            recommended: p.recommended,
            extraTarget: target,
            totalTarget: target,
            monthlySafe,
            dailySafe: Math.round(monthlySafe / 30),
          };
        });

    const activePresetObj =
      computedPresets.find((p) => p.key === selectedPreset) ?? computedPresets[0];
    const extraSavingsTarget =
      selectedPreset === "custom"
        ? parseNumericInput(customSavingsRaw)
        : (activePresetObj?.extraTarget ?? 0);
    const totalSavingsTarget = hasActiveAutoSavings
      ? observedAuto + extraSavingsTarget
      : extraSavingsTarget;

    const daysRemaining = computeDaysRemainingForCycle(cycleStartDay, timezone);
    const cycleSafeTotal =
      incomeNum > 0 ? incomeNum - fixedTotalBase - totalSavingsTarget : 0;
    const dailySafe = incomeNum > 0 ? cycleSafeTotal / daysRemaining : 0;
    const isTight = incomeNum > 0 && cycleSafeTotal <= 0;

    return {
      incomeNum,
      fixedTotalBase,
      observedAuto,
      hasActiveAutoSavings,
      computedPresets,
      extraSavingsTarget,
      totalSavingsTarget,
      daysRemaining,
      cycleSafeTotal,
      dailySafe,
      isTight,
    };
  }, [
    monthlyIncomeRaw,
    obligations,
    effectiveObservedSavings,
    baseCurrency,
    jpyToVndRate,
    selectedPreset,
    customSavingsRaw,
    cycleStartDay,
    timezone,
  ]);

  const accruedCardLiability = useMemo(() => {
    const raw = toNumeric(analysis?.accrued_card_liability_base);
    if (raw <= 0) return 0;
    const analysisCcy = analysis?.primary_currency ?? baseCurrency;
    return Math.round(convertCurrencyDisplay(raw, analysisCcy, baseCurrency, jpyToVndRate));
  }, [analysis, baseCurrency, jpyToVndRate]);

  const groupedWallets = useMemo(() => {
    return {
      daily: wallets.filter((w) => w.usageMode === "daily"),
      savings: wallets.filter((w) => w.usageMode === "savings_investment"),
      occasional: wallets.filter((w) => w.usageMode === "occasional_trip"),
    };
  }, [wallets]);

  const handleAddQuickWallet = (preset: WalletQuickPreset) => {
    setWallets((prev) => {
      if (prev.some((w) => w.institution.toLowerCase() === preset.institution.toLowerCase())) {
        return prev;
      }
      const ccy = preset.currency === "BASE" ? baseCurrency : preset.currency;
      const mode: AccountUsageMode =
        livingContext === "jp_vn_bridge" && ccy === "VND" ? "occasional_trip" : preset.usageMode;
      return [
        ...prev,
        {
          id: `acct-${Date.now()}-${preset.id}`,
          name: lang === "vi" ? preset.labelVi : preset.labelEn,
          institution: preset.institution,
          accountType: preset.accountType,
          usageMode: mode,
          currency: ccy,
          balanceRaw: "",
        },
      ];
    });
  };

  const handleAddCustomObligation = () => {
    setObligations((prev) => [
      ...prev,
      {
        id: `ob-custom-${Date.now()}`,
        name: pick("Khoản cố định mới", "New fixed bill"),
        merchantPattern: "",
        amountRaw: "",
        currency: baseCurrency,
        dueDay: 25,
        enabled: true,
      },
    ]);
  };

  const handleConfirmSetup = async () => {
    setConfirming(true);
    setError(null);
    setConflictEmail(null);

    try {
      const accountsPayload: OnboardingAccountInput[] = wallets
        .filter((w) => w.name.trim().length > 0)
        .map((w) => ({
          name: w.name.trim(),
          institution: w.institution.trim() || w.name.trim(),
          currency: w.currency.toUpperCase(),
          account_type: w.accountType,
          usage_mode: w.usageMode,
          opening_balance: String(parseNumericInput(w.balanceRaw)),
        }));

      const obligationsPayload: OnboardingObligationInput[] = obligations
        .filter((ob) => ob.name.trim().length > 0 && parseNumericInput(ob.amountRaw) > 0)
        .map((ob) => ({
          name: ob.name.trim(),
          amount: String(parseNumericInput(ob.amountRaw)),
          currency: ob.currency.toUpperCase(),
          due_day: ob.dueDay,
          enabled: ob.enabled,
          merchant_pattern: (ob.merchantPattern || ob.name).trim(),
        }));

      const clarificationPayload: ClarificationAnswerInput[] = (
        analysis?.clarification_questions ?? []
      )
        .filter((q) => Boolean(clarificationSelections[q.id]))
        .map((q) => ({
          question_id: q.id,
          selected_option: clarificationSelections[q.id],
          kind: q.kind,
          merchant_pattern: q.merchant_pattern,
          account_institution: q.account_institution,
          amount: q.amount,
          currency: q.currency,
        }));

      const incomeVal = livePlan.incomeNum;
      const res = await completeOnboarding(token, {
        base_currency: baseCurrency,
        timezone,
        living_context: livingContext,
        transit_ic_mode:
          analysis?.effective_transit_ic_mode ??
          (transitSimpleMode ? "topup_as_transport" : "itemized"),
        cycle_start_day: cycleStartDay,
        monthly_income: incomeVal > 0 ? String(incomeVal) : null,
        observed_monthly_savings_base:
          livePlan.observedAuto > 0 ? String(livePlan.observedAuto) : "0",
        budget_mode: incomeVal > 0 ? "paycheck_cycle" : "liquid_balance",
        accounts: accountsPayload,
        obligations: obligationsPayload,
        clarification_answers: clarificationPayload,
        monthly_savings_target: String(livePlan.totalSavingsTarget),
        claim_email: isGuest && claimEmail.trim() ? claimEmail.trim() : null,
        analysis_id: analysis?.analysis_id ?? null,
        import_transactions: Boolean(analysis && analysis.transactions_count > 0 && importHistory),
        onboarding_completed: true,
      });

      onCompleted(res);
    } catch (err) {
      if (err instanceof ApiError && err.status === 409 && err.code === "email_already_exists") {
        setConflictEmail(claimEmail.trim().toLowerCase());
        setError(null);
      } else {
        const msg =
          err instanceof Error
            ? err.message
            : pick(
                "Không thể hoàn tất thiết lập. Vui lòng thử lại.",
                "Could not save setup. Please try again."
              );
        setError(msg);
        onToast(msg, "warn");
      }
    } finally {
      setConfirming(false);
    }
  };

  const handleSwitchToExistingAccount = async () => {
    if (!conflictEmail) return;
    setSwitchingAccount(true);
    setError(null);
    try {
      const authRes = await loginDevUser({
        email: conflictEmail,
        display_name: conflictEmail.split("@")[0] || "AnFlow User",
        base_currency: baseCurrency,
        timezone,
      });

      let imported = 0;
      if (analysis && analysis.transactions_count > 0 && transferOnSwitch) {
        try {
          const transferRes = await importStagedFromGuest(authRes.access_token, {
            analysis_id: analysis.analysis_id,
            guest_token: token,
          });
          imported = transferRes.imported_transactions_count;
        } catch {
          // Non-fatal: still switch smoothly into existing account
        }
      }

      onSwitchExistingAccount(authRes, imported);
    } catch (err) {
      const msg =
        err instanceof Error
          ? err.message
          : pick("Không thể đăng nhập vào tài khoản cũ.", "Could not sign in to existing account.");
      setError(msg);
    } finally {
      setSwitchingAccount(false);
    }
  };

  const clarifications: OnboardingClarificationQuestion[] =
    analysis?.clarification_questions ?? [];
  const hasClarifications = clarifications.length > 0;
  const totalSteps = analysis && !hasClarifications ? 2 : 3;
  const displayStep = step === 3 && totalSteps === 2 ? 2 : step;

  const needsIncomeHint =
    analysis?.income_status === "needs_input" && parseNumericInput(monthlyIncomeRaw) <= 0;

  const canAnalyze =
    selectedFiles.length > 0 ||
    bioText.trim().length > 0 ||
    recordedAudio !== null ||
    selectedInstitutions.length > 0;

  const manualWalletsForTip = useMemo(
    () =>
      wallets
        .filter(
          (w) =>
            w.accountType !== "cash" &&
            w.usageMode !== "savings_investment" &&
            !(analysis?.supports_email_autoforward_banks ?? []).includes(w.institution)
        )
        .map((w) => w.name)
        .slice(0, 3),
    [wallets, analysis]
  );

  const renderWalletRow = (w: EditableWallet) => (
    <div
      key={w.id}
      data-testid={`detected-wallet-${w.institution.toLowerCase().replace(/\s+/g, "-")}`}
      className="space-y-2 rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-2.5"
    >
      <div className="flex items-center gap-2">
        <div className="min-w-0 flex-1 pl-0.5">
          <p className="truncate text-xs font-semibold text-[var(--fg-primary)]">
            {w.name}
          </p>
          <p className="text-[10px] text-[var(--fg-muted)]">
            {localizeAccountType(w.accountType, lang)}
          </p>
        </div>

        <button
          type="button"
          onClick={() =>
            setWallets((prev) =>
              prev.map((item) =>
                item.id === w.id
                  ? { ...item, currency: cycleWalletCurrency(item.currency) }
                  : item
              )
            )
          }
          title={pick("Chạm để đổi mã tiền tệ", "Tap to cycle currency")}
          className="flex min-h-[44px] shrink-0 items-center rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-2.5 font-mono text-[11px] font-medium text-[var(--fg-secondary)]"
        >
          {w.currency}
        </button>

        <div className="w-[104px] shrink-0 sm:w-[132px]">
          <Input
            inputMode="numeric"
            value={w.balanceRaw}
            onChange={(e) => {
              const cleaned = e.target.value.replace(/[^\d.,]/g, "");
              setWallets((prev) =>
                prev.map((item) =>
                  item.id === w.id ? { ...item, balanceRaw: cleaned } : item
                )
              );
            }}
            placeholder={pick("Số dư (tùy chọn)", "Balance")}
            aria-label={pick(`Số dư ${w.name} (tùy chọn)`, `${w.name} optional balance`)}
            className="font-mono text-right text-xs tabular-nums"
          />
        </div>

        <button
          type="button"
          onClick={() => setWallets((prev) => prev.filter((item) => item.id !== w.id))}
          aria-label={pick(`Bỏ ${w.name}`, `Remove ${w.name}`)}
          className="flex min-h-[44px] min-w-[44px] shrink-0 items-center justify-center rounded-full text-[var(--fg-muted)] hover:bg-[var(--bg-subtle)] hover:text-[var(--fg-primary)]"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      {/* 1-tap Usage Mode switch pill */}
      <div className="flex items-center justify-between gap-2 border-t border-[var(--border-hairline)] pt-2">
        <span className="text-[10px] text-[var(--fg-muted)]">
          {pick("Vai trò ví:", "Role:")}
        </span>
        <button
          type="button"
          onClick={() =>
            setWallets((prev) =>
              prev.map((item) =>
                item.id === w.id
                  ? { ...item, usageMode: cycleUsageMode(item.usageMode) }
                  : item
              )
            )
          }
          data-testid={`wallet-mode-${w.institution.toLowerCase().replace(/\s+/g, "-")}`}
          className={cn(
            "inline-flex min-h-[44px] items-center gap-1.5 rounded-full border px-3 text-[11px] font-medium transition-colors",
            w.usageMode === "occasional_trip"
              ? "border-[var(--accent-warn)]/40 bg-[var(--accent-warn-soft)] text-[var(--accent-warn)]"
              : w.usageMode === "savings_investment"
                ? "border-[var(--accent-safe)]/40 bg-[var(--accent-safe-soft)] text-[var(--accent-safe)]"
                : "border-[var(--border-hairline)] bg-[var(--bg-elevated)] text-[var(--fg-secondary)]"
          )}
        >
          {w.usageMode === "occasional_trip" && <Plane className="h-3 w-3" />}
          {w.usageMode === "savings_investment" && <TrendingUp className="h-3 w-3" />}
          {w.usageMode === "daily" && <Wallet className="h-3 w-3" />}
          <span>{localizeUsageMode(w.usageMode, lang)}</span>
        </button>
      </div>
    </div>
  );

  return (
    <section
      aria-label={pick("Thiết lập dòng tiền cùng AnFlow", "AnFlow Guided Setup")}
      data-testid="quick-onboarding-card"
      className="overflow-hidden rounded-[16px] border border-[var(--border-hairline)] bg-[var(--bg-surface)]"
    >
      {/* Subtle Nothing .bg-dot-matrix Header Band */}
      <div className="relative overflow-hidden border-b border-[var(--border-hairline)] bg-[var(--bg-surface)] px-5 py-4">
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-0 bg-dot-matrix opacity-[0.06] dark:opacity-[0.09]"
        />
        <div className="relative z-10 space-y-3">
          <div className="flex items-center justify-between gap-3">
            <div className="flex min-w-0 items-center gap-2">
              <span className="h-2 w-2 shrink-0 rounded-full bg-[var(--accent-safe)]" />
              <span className="micro-label truncate tracking-[0.08em]">
                {pick("ĐỒNG KIẾN TẠO DÒNG TIỀN", "GUIDED SETUP")}
              </span>
            </div>
            <span
              data-testid="onboarding-step-indicator"
              className="money-num shrink-0 whitespace-nowrap text-[11px] font-medium uppercase tracking-[0.1em] text-[var(--fg-primary)]"
            >
              {pick(`NHỊP 0${displayStep} / 0${totalSteps}`, `STEP 0${displayStep} / 0${totalSteps}`)}
            </span>
          </div>

          {/* Monochrome 2- or 3-segment progress bar */}
          <div
            className={cn("grid gap-1.5", totalSteps === 3 ? "grid-cols-3" : "grid-cols-2")}
            aria-hidden="true"
          >
            {Array.from({ length: totalSteps }, (_, i) => i + 1).map((idx) => (
              <div
                key={idx}
                className={cn(
                  "h-1 rounded-full transition-colors duration-200",
                  idx <= displayStep ? "bg-[var(--fg-primary)]" : "bg-[var(--bg-subtle)]"
                )}
              />
            ))}
          </div>

          <div>
            <h1 className="text-lg font-semibold tracking-tight text-[var(--fg-primary)]">
              {step === 1
                ? pick("Làm quen nhanh", "Quick context")
                : step === 2
                  ? pick("Chỉ hỏi 1–3 điểm cần bạn chốt", "1–3 quick clarifications")
                  : pick("Bức tranh dòng tiền của bạn", "Your living cash flow")}
            </h1>
            <p className="mt-1 text-xs leading-relaxed text-[var(--fg-secondary)]">
              {step === 1
                ? pick(
                    "Chọn nơi sống & nguồn tiền trong 10 giây, kèm tối đa 15 ảnh lịch sử hoặc sao kê để AnFlow dựng sẵn kế hoạch chi tiêu cho bạn.",
                    "Pick your living setup & wallets in 10 seconds, plus up to 15 screenshots or statements — AnFlow maps your cash flow automatically."
                  )
                : step === 2
                  ? pick(
                      "Chạm chọn 1 lần để AnFlow phân loại chính xác cả lịch sử vừa tải lẫn mọi giao dịch sau này.",
                      "Tap once so AnFlow classifies both your uploaded history and future entries accurately."
                    )
                  : pick(
                      "Mọi con số đều cập nhật tức thì khi bạn chạm sửa — luôn rõ ràng trước khi vào sổ chính.",
                      "Every number updates instantaneously as you adjust — clear and calm before entering your ledger."
                    )}
            </p>
          </div>
        </div>
      </div>

      {/* Body */}
      <div className="p-5 space-y-5">
        {/* ================================================================ */}
        {/* NHỊP 1 — 10-SECOND CONTEXT PRIOR + MULTI-WAVE UPLOAD (MAX 15)    */}
        {/* ================================================================ */}
        {step === 1 && (
          <div className="space-y-4" data-testid="onboarding-step-1">
            {/* 1A. Living Context Selector (3 Chips) */}
            <div className="space-y-2">
              <div className="flex items-center gap-1.5">
                <Globe className="h-3.5 w-3.5 text-[var(--fg-muted)]" />
                <span className="text-xs font-semibold text-[var(--fg-primary)]">
                  {pick("Bạn đang sống ở đâu?", "Where are you based?")}
                </span>
              </div>
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                {LIVING_CONTEXT_OPTIONS.map((opt) => {
                  const active = livingContext === opt.key;
                  return (
                    <button
                      key={opt.key}
                      type="button"
                      disabled={analyzing}
                      onClick={() => {
                        setLivingContext(opt.key);
                        setError(null);
                      }}
                      data-testid={`living-context-${opt.key}`}
                      className={cn(
                        "flex min-h-[52px] flex-col items-start justify-center rounded-[12px] border px-3 py-2 text-left transition-colors",
                        active
                          ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                          : "border-[var(--border-hairline)] bg-[var(--bg-elevated)] text-[var(--fg-primary)] hover:border-[var(--border-strong)]"
                      )}
                    >
                      <span className="text-xs font-semibold leading-snug">
                        {lang === "vi" ? opt.labelVi : opt.labelEn}
                      </span>
                      <span
                        className={cn(
                          "mt-0.5 font-mono text-[10px]",
                          active ? "opacity-80" : "text-[var(--fg-muted)]"
                        )}
                      >
                        {lang === "vi" ? opt.subVi : opt.subEn}
                      </span>
                    </button>
                  );
                })}
              </div>
            </div>

            {/* 1B. Ecosystem Institution Quick Chips */}
            <div className="space-y-2">
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs font-semibold text-[var(--fg-primary)]">
                  {pick("Ngân hàng, thẻ & ví bạn thường dùng", "Banks, cards & wallets you use")}
                </span>
                <span className="text-[11px] text-[var(--fg-muted)]">
                  {pick("Chọn nhanh (tùy chọn)", "Quick select (optional)")}
                </span>
              </div>
              <div className="flex flex-wrap gap-1.5">
                {visibleChips.map((chip) => {
                  const selected = selectedInstitutions.includes(chip.value);
                  return (
                    <button
                      key={chip.id}
                      type="button"
                      disabled={analyzing}
                      onClick={() => toggleInstitution(chip.value)}
                      data-testid={`inst-chip-${chip.id}`}
                      className={cn(
                        "inline-flex min-h-[44px] items-center gap-1.5 rounded-full border px-3 text-xs font-medium transition-colors",
                        selected
                          ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                          : "border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-secondary)] hover:border-[var(--border-strong)] hover:text-[var(--fg-primary)]"
                      )}
                    >
                      {selected && <Check className="h-3.5 w-3.5 shrink-0" />}
                      <span>{lang === "vi" ? chip.labelVi : chip.labelEn}</span>
                    </button>
                  );
                })}
              </div>

              {/* Lightweight Transit IC Toggle (shown when PASMO or Suica selected) */}
              {hasTransitSelected && (
                <button
                  type="button"
                  role="switch"
                  aria-checked={transitSimpleMode}
                  onClick={() => setTransitSimpleMode((prev) => !prev)}
                  data-testid="transit-ic-mode-toggle"
                  className="flex min-h-[52px] w-full items-center justify-between gap-3 rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-3.5 py-2.5 text-left"
                >
                  <div className="flex min-w-0 items-start gap-2.5">
                    <Train className="mt-0.5 h-4 w-4 shrink-0 text-[var(--fg-secondary)]" />
                    <div className="min-w-0">
                      <p className="text-xs font-semibold text-[var(--fg-primary)]">
                        {pick(
                          "Tính thẳng lúc nạp là tiền Đi lại",
                          "Count transit top-ups directly as Transport"
                        )}
                      </p>
                      <p className="mt-0.5 text-[11px] leading-relaxed text-[var(--fg-muted)]">
                        {pick(
                          "Không cần chụp lịch sử thẻ tàu — nếu bạn tải ảnh PASMO/Suica thì AnFlow tự tách từng chuyến.",
                          "No need to screenshot PASMO/Suica — auto-upgrades if you upload ride history."
                        )}
                      </p>
                    </div>
                  </div>
                  <div
                    className={cn(
                      "flex h-6 w-11 shrink-0 items-center rounded-full p-0.5 transition-colors",
                      transitSimpleMode ? "bg-[var(--accent-safe)]" : "bg-[var(--border-strong)]"
                    )}
                  >
                    <span
                      className={cn(
                        "h-5 w-5 rounded-full bg-white transition-transform",
                        transitSimpleMode ? "translate-x-5" : "translate-x-0"
                      )}
                    />
                  </div>
                </button>
              )}
            </div>

            {/* 1C. Multi-File Dropzone (Up to 15 files/wave: CSV, XLSX, XLS, PDF, Images) */}
            <div
              onDragOver={(e) => {
                e.preventDefault();
                setIsDragging(true);
              }}
              onDragLeave={() => setIsDragging(false)}
              onDrop={(e) => {
                e.preventDefault();
                setIsDragging(false);
                addFiles(e.dataTransfer.files);
              }}
              className={cn(
                "rounded-[14px] border border-dashed p-4 transition-colors",
                isDragging
                  ? "border-[var(--fg-primary)] bg-[var(--bg-subtle)]"
                  : "border-[var(--border-strong)] bg-[var(--bg-elevated)]"
              )}
            >
              <input
                ref={fileInputRef}
                type="file"
                multiple
                accept={ACCEPTED_FILE_TYPES}
                data-testid="onboarding-file-input"
                onChange={(e) => {
                  if (e.target.files) addFiles(e.target.files);
                  e.target.value = "";
                }}
                className="sr-only"
              />

              <button
                type="button"
                onClick={() => fileInputRef.current?.click()}
                disabled={analyzing}
                data-testid="onboarding-upload-trigger"
                className="flex min-h-[64px] w-full items-center gap-3 text-left"
              >
                <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)]">
                  <Upload className="h-5 w-5 text-[var(--fg-primary)]" />
                </div>
                <div className="min-w-0 flex-1">
                  <div className="flex items-center justify-between gap-2">
                    <p className="text-sm font-semibold text-[var(--fg-primary)]">
                      {pick("Tải ảnh lịch sử hoặc sao kê", "Upload history screenshots or statements")}
                    </p>
                    <span className="money-num shrink-0 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-2 py-0.5 text-[10px] font-medium text-[var(--fg-secondary)]">
                      {selectedFiles.length}/{MAX_FILES}
                    </span>
                  </div>
                  <p className="mt-0.5 text-xs leading-relaxed text-[var(--fg-secondary)]">
                    {pick(
                      "Hỗ trợ tối đa 15 tệp/lượt (CSV, Excel .xlsx/.xls, PDF, ảnh chụp PayPay/VCB/TPBank/MoMo · 10MB/tệp)",
                      "Up to 15 files/wave (CSV, Excel .xlsx/.xls, PDF, or history screenshots · 10MB/file)"
                    )}
                  </p>
                </div>
              </button>

              {selectedFiles.length > 0 && (
                <div className="mt-3 flex flex-wrap gap-1.5 border-t border-[var(--border-hairline)] pt-3">
                  {selectedFiles.map((file, idx) => {
                    const isStatement = /\.(csv|xlsx|xls|pdf)$/i.test(file.name);
                    return (
                      <div
                        key={`${file.name}-${file.size}-${idx}`}
                        data-testid={`selected-file-chip-${idx}`}
                        className="inline-flex max-w-full items-center gap-1.5 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] pl-2.5 pr-1 py-0.5 text-xs"
                      >
                        {isStatement ? (
                          <FileSpreadsheet className="h-3.5 w-3.5 shrink-0 text-[var(--fg-secondary)]" />
                        ) : (
                          <ImageIcon className="h-3.5 w-3.5 shrink-0 text-[var(--fg-secondary)]" />
                        )}
                        <span className="max-w-[150px] truncate font-medium text-[var(--fg-primary)]">
                          {file.name}
                        </span>
                        <span className="money-num shrink-0 text-[10px] text-[var(--fg-muted)]">
                          {formatFileSize(file.size)}
                        </span>
                        <button
                          type="button"
                          onClick={() => removeFile(idx)}
                          aria-label={pick(`Bỏ ${file.name}`, `Remove ${file.name}`)}
                          className="flex min-h-[44px] min-w-[44px] shrink-0 items-center justify-center rounded-full text-[var(--fg-muted)] hover:bg-[var(--bg-subtle)] hover:text-[var(--fg-primary)]"
                        >
                          <X className="h-3.5 w-3.5" />
                        </button>
                      </div>
                    );
                  })}
                </div>
              )}

              {/* Explicit validation notices (NEVER silently drop files!) */}
              {fileNotices.length > 0 && (
                <div
                  data-testid="onboarding-file-validation-notice"
                  className="mt-3 flex items-start gap-2 rounded-[10px] border border-[var(--accent-warn)]/40 bg-[var(--accent-warn-soft)] px-3 py-2 text-xs text-[var(--accent-warn)]"
                >
                  <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                  <div className="space-y-0.5">
                    {fileNotices.map((msg, i) => (
                      <p key={i}>{msg}</p>
                    ))}
                  </div>
                </div>
              )}
            </div>

            {/* 1D. Quick Bio Note + 10s Voice Strip */}
            <div className="space-y-2.5">
              <div className="flex items-center justify-between gap-2">
                <label
                  htmlFor="onboarding-bio-textarea"
                  className="text-xs font-semibold text-[var(--fg-primary)]"
                >
                  {pick("Ghi chú nhanh hoặc nói 10 giây (tùy chọn)", "Quick note or 10s voice (optional)")}
                </label>
                <button
                  type="button"
                  onClick={() => void toggleVoiceRecord()}
                  disabled={analyzing}
                  data-testid="onboarding-voice-btn"
                  className={cn(
                    "inline-flex min-h-[44px] items-center gap-1.5 rounded-full border px-3 text-xs font-medium transition-colors",
                    isRecording
                      ? "border-[var(--accent-signal)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                      : "border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-secondary)] hover:border-[var(--border-strong)] hover:text-[var(--fg-primary)]"
                  )}
                >
                  {isRecording ? (
                    <>
                      <span className="h-2 w-2 rounded-full bg-[var(--accent-signal)] animate-signal-dot" />
                      <Square className="h-3 w-3 fill-current" />
                      <span className="money-num">00:{String(recordSec).padStart(2, "0")}</span>
                    </>
                  ) : (
                    <>
                      <Mic className="h-3.5 w-3.5" />
                      <span>{pick("Nói 10s", "10s Voice")}</span>
                    </>
                  )}
                </button>
              </div>

              <textarea
                id="onboarding-bio-textarea"
                rows={2}
                value={bioText}
                onChange={(e) => {
                  setBioText(e.target.value);
                  setError(null);
                }}
                disabled={analyzing}
                data-testid="onboarding-bio-input"
                placeholder={pick(
                  "Ví dụ: Lương ngày 25 khoảng 30 man, nhà 7 man, gửi gia đình 5 man...",
                  "e.g., Payday 25th around 300k JPY, rent 70k, send family 50k..."
                )}
                className="w-full resize-none rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-3.5 py-2.5 text-sm leading-relaxed text-[var(--fg-primary)] placeholder:text-[var(--fg-muted)] focus:border-[var(--fg-primary)] focus:outline-none"
              />

              {recordedAudio && (
                <div className="flex items-center justify-between gap-2 rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-3 py-1.5 text-xs">
                  <span className="inline-flex items-center gap-2 text-[var(--fg-primary)]">
                    <span className="h-2 w-2 rounded-full bg-[var(--accent-safe)]" />
                    {pick(
                      `Đã thu âm (${formatFileSize(recordedAudio.size)})`,
                      `Voice clip ready (${formatFileSize(recordedAudio.size)})`
                    )}
                  </span>
                  <button
                    type="button"
                    onClick={() => setRecordedAudio(null)}
                    aria-label={pick("Xóa bản thu âm", "Remove recording")}
                    className="flex min-h-[44px] min-w-[44px] items-center justify-center rounded-full text-[var(--fg-muted)] hover:text-[var(--fg-primary)]"
                  >
                    <X className="h-4 w-4" />
                  </button>
                </div>
              )}

              {micNote && (
                <p className="rounded-[10px] border border-[var(--accent-warn)]/35 bg-[var(--accent-warn-soft)] px-3 py-2 text-xs text-[var(--accent-warn)]">
                  {micNote}
                </p>
              )}

              {/* Context-matched starter templates */}
              <div className="space-y-1.5">
                {STARTER_BIOS_BY_CONTEXT[livingContext].map((tpl, idx) => {
                  const text = lang === "vi" ? tpl.vi : tpl.en;
                  const active = bioText.trim() === text;
                  return (
                    <button
                      key={`${livingContext}-${idx}`}
                      type="button"
                      disabled={analyzing}
                      onClick={() => {
                        setBioText(text);
                        setError(null);
                      }}
                      data-testid={`bio-starter-chip-${idx}`}
                      className={cn(
                        "flex min-h-[44px] w-full items-center justify-between gap-2 rounded-[12px] border px-3.5 py-2 text-left text-xs leading-snug transition-colors",
                        active
                          ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                          : "border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-secondary)] hover:border-[var(--border-strong)] hover:text-[var(--fg-primary)]"
                      )}
                    >
                      <span className="min-w-0 flex-1">{text}</span>
                      <Sparkles className="h-3.5 w-3.5 shrink-0 opacity-70" />
                    </button>
                  );
                })}
              </div>
            </div>

            {analyzing && (
              <div
                data-testid="onboarding-analyzing-state"
                className="flex items-center gap-3 rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-4 py-3.5"
              >
                <Loader2 className="h-4 w-4 shrink-0 animate-spin text-[var(--fg-primary)]" />
                <p className="text-xs font-medium text-[var(--fg-primary)]">
                  {pick(
                    "AnFlow đang đọc lịch sử & dựng bức tranh dòng tiền cho bạn...",
                    "AnFlow is reading your history & building your cash flow picture..."
                  )}
                </p>
              </div>
            )}

            <Button
              type="button"
              size="lg"
              disabled={analyzing || skipping || !canAnalyze}
              onClick={() => void handleAnalyze()}
              data-testid="onboarding-analyze-btn"
              className="w-full justify-between px-5 text-sm font-semibold"
            >
              <span className="inline-flex items-center gap-2">
                <Sparkles className="h-4 w-4" />
                {analyzing
                  ? pick("Đang phân tích...", "Analyzing...")
                  : pick("Tiếp tục & Dựng dòng tiền", "Continue & Build Cash Flow")}
              </span>
              <ArrowRight className="h-4 w-4" />
            </Button>

            <div className="flex items-start gap-2 rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-3.5 py-2.5">
              <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-[var(--accent-safe)]" />
              <p className="text-[11px] leading-relaxed text-[var(--fg-secondary)]">
                {pick(
                  "Ảnh & sao kê gốc bị xóa ngay sau khi đọc · Tên riêng & số tài khoản tự động được che",
                  "Original images & statements are deleted immediately after reading · Personal identifiers are hidden automatically"
                )}
              </p>
            </div>

            {error && (
              <div className="flex items-start gap-2 rounded-[12px] border border-[var(--accent-warn)]/40 bg-[var(--accent-warn-soft)] px-3.5 py-2.5 text-xs text-[var(--accent-warn)]">
                <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
                <span>{error}</span>
              </div>
            )}

            <div className="pt-1 text-center">
              <button
                type="button"
                disabled={analyzing || skipping}
                onClick={() => void handleSkipToEmpty()}
                data-testid="onboarding-skip-empty-btn"
                className="inline-flex min-h-[44px] items-center justify-center px-3 text-xs font-medium text-[var(--fg-muted)] underline-offset-4 hover:text-[var(--fg-primary)] hover:underline"
              >
                {skipping
                  ? pick("Đang mở sổ...", "Opening ledger...")
                  : pick("Bỏ qua, vào thẳng sổ trống", "Skip and open an empty ledger")}
              </button>
            </div>
          </div>
        )}

        {/* ================================================================ */}
        {/* NHỊP 2 — 1-TAP CLARIFICATION CARDS (MAX 3, AUTO-SKIPPED IF 0)    */}
        {/* ================================================================ */}
        {step === 2 && analysis && hasClarifications && (
          <div className="space-y-4" data-testid="onboarding-step-2-clarifications">
            <div className="space-y-3">
              {clarifications.map((q, qIdx) => {
                const chosen = clarificationSelections[q.id] ?? q.default_option ?? "";
                return (
                  <article
                    key={q.id}
                    data-testid={`clarification-card-${q.kind}`}
                    className="space-y-3 rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-4"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="micro-label">
                        {pick(
                          `CÂU HỎI 0${qIdx + 1} / 0${clarifications.length}`,
                          `QUESTION 0${qIdx + 1} / 0${clarifications.length}`
                        )}
                      </span>
                      {q.amount && q.currency && (
                        <span className="money-num rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-2.5 py-0.5 text-xs font-semibold text-[var(--fg-primary)]">
                          {formatMoney(q.amount, q.currency)}
                        </span>
                      )}
                    </div>

                    <div className="space-y-1">
                      <h2 className="text-sm font-semibold leading-snug text-[var(--fg-primary)]">
                        {lang === "vi" ? q.title_vi : q.title_en}
                      </h2>
                      <p className="text-xs leading-relaxed text-[var(--fg-secondary)]">
                        {lang === "vi" ? q.subtitle_vi : q.subtitle_en}
                      </p>
                    </div>

                    <div className="space-y-2">
                      {q.options.map((opt) => {
                        const isSelected = chosen === opt.value;
                        return (
                          <button
                            key={opt.value}
                            type="button"
                            onClick={() =>
                              setClarificationSelections((prev) => ({
                                ...prev,
                                [q.id]: opt.value,
                              }))
                            }
                            data-testid={`clarification-opt-${q.kind}-${opt.value}`}
                            className={cn(
                              "flex min-h-[52px] w-full items-start gap-3 rounded-[12px] border px-3.5 py-2.5 text-left transition-colors",
                              isSelected
                                ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                                : "border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-primary)] hover:border-[var(--border-strong)]"
                            )}
                          >
                            <div
                              className={cn(
                                "mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full border",
                                isSelected
                                  ? "border-[var(--bg-canvas)] bg-[var(--bg-canvas)] text-[var(--fg-primary)]"
                                  : "border-[var(--border-strong)] bg-transparent"
                              )}
                            >
                              {isSelected && <Check className="h-3 w-3 stroke-[2.5]" />}
                            </div>
                            <div className="min-w-0 flex-1">
                              <div className="flex items-center gap-1.5">
                                <span className="text-xs font-semibold leading-snug">
                                  {lang === "vi" ? opt.label_vi : opt.label_en}
                                </span>
                                {opt.recommended && (
                                  <span
                                    className={cn(
                                      "h-1.5 w-1.5 shrink-0 rounded-full",
                                      isSelected ? "bg-[var(--accent-safe)]" : "bg-[var(--accent-safe)]"
                                    )}
                                  />
                                )}
                              </div>
                              <p
                                className={cn(
                                  "mt-0.5 text-[11px] leading-relaxed",
                                  isSelected ? "opacity-85" : "text-[var(--fg-secondary)]"
                                )}
                              >
                                {lang === "vi" ? opt.description_vi : opt.description_en}
                              </p>
                            </div>
                          </button>
                        );
                      })}
                    </div>
                  </article>
                );
              })}
            </div>

            <div className="flex items-center gap-2.5 pt-1">
              <Button
                type="button"
                variant="outline"
                size="lg"
                onClick={() => setStep(1)}
                className="shrink-0 px-3.5 text-xs font-medium"
              >
                <ArrowLeft className="h-4 w-4" />
                {pick("Quay lại", "Back")}
              </Button>
              <Button
                type="button"
                size="lg"
                onClick={() => {
                  applyClarificationAnswersToStep3(analysis, clarificationSelections);
                  setStep(3);
                }}
                data-testid="onboarding-clarifications-next-btn"
                className="flex-1 justify-between px-5 text-sm font-semibold"
              >
                <span>{pick("Tiếp tục xem dòng tiền", "Continue to cash flow")}</span>
                <ArrowRight className="h-4 w-4" />
              </Button>
            </div>
          </div>
        )}

        {/* ================================================================ */}
        {/* NHỊP 3 — LIVING PAYCHECK WATERFALL & 1-TAP EDITABLE CONFIRMATION */}
        {/* ================================================================ */}
        {step === 3 && analysis && (
          <div className="space-y-5" data-testid="onboarding-step-3-waterfall">
            {/* Hidden Multi-Wave Merge File Input */}
            <input
              ref={mergeFileInputRef}
              type="file"
              multiple
              accept={ACCEPTED_FILE_TYPES}
              data-testid="onboarding-merge-file-input"
              onChange={(e) => {
                if (e.target.files) void handleMergeMoreFiles(e.target.files);
                e.target.value = "";
              }}
              className="sr-only"
            />

            {/* Partial-Failure Calm Warning Strip */}
            {analysis.warnings.length > 0 && (
              <div
                data-testid="onboarding-partial-warning"
                className="flex items-start gap-2.5 rounded-[12px] border border-[var(--accent-warn)]/40 bg-[var(--accent-warn-soft)] px-3.5 py-2.5 text-xs text-[var(--accent-warn)]"
              >
                <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
                <div className="space-y-0.5">
                  {analysis.warnings.map((w, i) => (
                    <p key={i}>{w}</p>
                  ))}
                </div>
              </div>
            )}

            {/* LIVING PAYCHECK WATERFALL CARD (0ms Live Deterministic Updates) */}
            <div
              data-testid="living-paycheck-waterfall"
              className="rounded-[14px] border border-[var(--border-strong)] bg-[var(--bg-surface)] p-4 space-y-3"
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span
                    className={cn(
                      "h-2 w-2 shrink-0 rounded-full",
                      livePlan.isTight
                        ? "bg-[var(--accent-warn)]"
                        : livePlan.incomeNum > 0
                          ? "bg-[var(--accent-safe)]"
                          : "bg-[var(--border-strong)]"
                    )}
                  />
                  <span className="micro-label">
                    {pick("THÁC DÒNG TIỀN SỐNG", "LIVING PAYCHECK WATERFALL")}
                  </span>
                </div>
                {hasClarifications && (
                  <button
                    type="button"
                    onClick={() => setStep(2)}
                    className="inline-flex min-h-[44px] items-center gap-1 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-3 text-[11px] font-medium text-[var(--fg-secondary)] hover:border-[var(--border-strong)] hover:text-[var(--fg-primary)]"
                  >
                    {pick(`Chỉnh ${clarifications.length} câu trả lời`, `Edit ${clarifications.length} answers`)}
                  </button>
                )}
              </div>

              {/* Waterfall Rows */}
              <div className="space-y-2 text-xs">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[var(--fg-secondary)]">
                    {pick("Thu nhập chu kỳ (+)", "Cycle income (+)")}
                  </span>
                  <span className="money-num font-semibold text-[var(--fg-primary)]">
                    {livePlan.incomeNum > 0
                      ? formatMoney(livePlan.incomeNum, baseCurrency, { signed: true })
                      : "—"}
                  </span>
                </div>

                {livePlan.observedAuto > 0 && (
                  <div
                    data-testid="waterfall-observed-savings-row"
                    className="flex items-center justify-between gap-2 rounded-[10px] border border-[var(--accent-safe)]/30 bg-[var(--accent-safe-soft)] px-2.5 py-1.5"
                  >
                    <div className="flex min-w-0 items-center gap-1.5">
                      <TrendingUp className="h-3.5 w-3.5 shrink-0 text-[var(--accent-safe)]" />
                      <span className="truncate font-medium text-[var(--fg-primary)]">
                        {pick(
                          "Đầu tư / Tích lũy tự động đang chạy (−)",
                          "Active auto-savings / investing (−)"
                        )}
                      </span>
                    </div>
                    <span className="money-num shrink-0 font-semibold text-[var(--accent-safe)]">
                      −{formatMoney(livePlan.observedAuto, baseCurrency)}
                    </span>
                  </div>
                )}

                <div className="flex items-center justify-between gap-2">
                  <span className="text-[var(--fg-secondary)]">
                    {pick("Khoản cố định & Gia đình (−)", "Fixed bills & Family (−)")}
                  </span>
                  <span className="money-num font-medium text-[var(--fg-primary)]">
                    −{formatMoney(livePlan.fixedTotalBase, baseCurrency)}
                  </span>
                </div>

                <div className="flex items-center justify-between gap-2">
                  <span className="text-[var(--fg-secondary)]">
                    {livePlan.observedAuto > 0
                      ? pick("Tiết kiệm thêm (−)", "Extra savings (−)")
                      : pick("Mục tiêu tiết kiệm (−)", "Savings target (−)")}
                  </span>
                  <span className="money-num font-medium text-[var(--fg-primary)]">
                    −{formatMoney(livePlan.extraSavingsTarget, baseCurrency)}
                  </span>
                </div>
              </div>

              {/* Hero Daily Safe-to-Spend Result */}
              <div
                data-testid="onboarding-live-sts-card"
                className="border-t border-[var(--border-hairline)] pt-3 space-y-1"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="micro-label">
                    {pick("HÔM NAY CÓ THỂ TIÊU", "SAFE TO SPEND TODAY")}
                  </span>
                  <Badge variant={livePlan.isTight ? "warn" : "outline"}>
                    {livePlan.isTight
                      ? pick("Hơi sát", "Tight")
                      : pick(`Còn ${livePlan.daysRemaining} ngày`, `${livePlan.daysRemaining}d left`)}
                  </Badge>
                </div>
                <div className="flex flex-wrap items-baseline justify-between gap-2">
                  <div className="flex items-baseline gap-1.5">
                    <span
                      data-testid="onboarding-live-sts-daily"
                      className="money-num text-3xl font-semibold tracking-tight text-[var(--fg-primary)]"
                    >
                      {formatMoney(livePlan.dailySafe, baseCurrency)}
                    </span>
                    <span className="text-xs text-[var(--fg-muted)]">
                      {pick("/ ngày", "/ day")}
                    </span>
                  </div>
                  {livePlan.incomeNum > 0 && (
                    <span className="money-num text-xs text-[var(--fg-secondary)]">
                      {formatMoney(livePlan.cycleSafeTotal, baseCurrency)}{" "}
                      <span className="font-sans text-[var(--fg-muted)]">
                        {pick("còn lại chu kỳ", "left this cycle")}
                      </span>
                    </span>
                  )}
                </div>
              </div>

              {/* Gentle Credit Card Liquidity Reminder */}
              {accruedCardLiability > 0 && (
                <div
                  data-testid="accrued-card-liability-note"
                  className="flex items-start gap-2 rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-3 py-2 text-[11px] leading-relaxed text-[var(--fg-secondary)]"
                >
                  <CreditCard className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[var(--accent-warn)]" />
                  <span>
                    {pick("Lưu ý thanh khoản nhẹ: Khoảng ", "Gentle liquidity note: About ")}
                    <span className="money-num font-semibold text-[var(--fg-primary)]">
                      {formatMoney(accruedCardLiability, baseCurrency)}
                    </span>
                    {pick(
                      " chi tiêu thẻ tín dụng dự kiến sắp trích nợ ngân hàng.",
                      " in credit card spending is expected to debit from your bank."
                    )}
                  </span>
                </div>
              )}
            </div>

            {/* BLOCK 1: Currency, Payday & Monthly Income */}
            <div className="space-y-3 rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3.5">
              <div className="flex items-center justify-between gap-2">
                <span className="micro-label">
                  {pick("01 · TIỀN TỆ & CHU KỲ LƯƠNG", "01 · CURRENCY & PAYDAY")}
                </span>
                <div className="flex items-center gap-1">
                  {(["JPY", "VND"] as PrimaryCurrency[]).map((ccy) => (
                    <button
                      key={ccy}
                      type="button"
                      onClick={() => {
                        setBaseCurrency(ccy);
                        setTimezone(ccy === "VND" ? "Asia/Ho_Chi_Minh" : "Asia/Tokyo");
                      }}
                      data-testid={`step3-currency-${ccy.toLowerCase()}`}
                      className={cn(
                        "min-h-[44px] rounded-full border px-3 font-mono text-xs font-medium transition-colors",
                        baseCurrency === ccy
                          ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                          : "border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-secondary)]"
                      )}
                    >
                      {ccy === "JPY" ? "JPY ¥" : "VND ₫"}
                    </button>
                  ))}
                </div>
              </div>

              <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                <div className="space-y-1">
                  <label
                    htmlFor="onboarding-payday-select"
                    className="block text-[11px] font-medium text-[var(--fg-secondary)]"
                  >
                    {pick("Ngày nhận lương hàng tháng", "Monthly payday")}
                  </label>
                  <select
                    id="onboarding-payday-select"
                    value={cycleStartDay}
                    onChange={(e) => setCycleStartDay(Number(e.target.value))}
                    data-testid="onboarding-payday-select"
                    className="min-h-[44px] w-full rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3 font-mono text-sm text-[var(--fg-primary)] focus:border-[var(--fg-primary)] focus:outline-none"
                  >
                    {Array.from({ length: 28 }, (_, i) => i + 1).map((day) => (
                      <option key={day} value={day}>
                        {pick(`Ngày ${day} hàng tháng`, `Day ${day} of month`)}
                      </option>
                    ))}
                  </select>
                </div>

                <div className="space-y-1">
                  <label
                    htmlFor="onboarding-income-input"
                    className="block text-[11px] font-medium text-[var(--fg-secondary)]"
                  >
                    {pick(`Thu nhập / chu kỳ (${baseCurrency})`, `Income / cycle (${baseCurrency})`)}
                  </label>
                  <Input
                    id="onboarding-income-input"
                    inputMode="numeric"
                    value={monthlyIncomeRaw}
                    onChange={(e) => setMonthlyIncomeRaw(e.target.value.replace(/[^\d.,]/g, ""))}
                    data-testid="onboarding-income-input"
                    placeholder={baseCurrency === "VND" ? "20000000" : "300000"}
                    className="font-mono text-sm tabular-nums bg-[var(--bg-surface)]"
                  />
                </div>
              </div>

              {needsIncomeHint && (
                <div
                  data-testid="onboarding-needs-income-hint"
                  className="flex items-start gap-2 rounded-[10px] border border-[var(--accent-warn)]/35 bg-[var(--accent-warn-soft)] px-3 py-2 text-xs text-[var(--accent-warn)]"
                >
                  <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                  <span>
                    {pick(
                      "Chưa thấy dòng lương trong dữ liệu tải lên — nhập nhanh thu nhập ở trên để Thác Dòng Tiền tính hạn mức ngày nhé.",
                      "No salary line detected yet — enter your income above so the waterfall computes your daily limit."
                    )}
                  </span>
                </div>
              )}
            </div>

            {/* BLOCK 2: Grouped Wallets (Daily vs Savings/Investing vs Occasional Trip) + Multi-Wave Merge */}
            <div className="space-y-3 rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3.5">
              <div className="flex items-center justify-between gap-2">
                <span className="micro-label">
                  {pick("02 · NGUỒN TIỀN & CHẾ ĐỘ VÍ", "02 · WALLETS & USAGE MODES")}
                </span>
                <span className="text-[11px] text-[var(--fg-muted)]">
                  {pick("Số dư: Tùy chọn", "Balance: Optional")}
                </span>
              </div>

              {/* Group A: Daily Wallets */}
              {groupedWallets.daily.length > 0 && (
                <div className="space-y-2">
                  <p className="text-[11px] font-semibold text-[var(--fg-secondary)]">
                    {pick("Ví dùng hàng ngày", "Daily wallets")}
                  </p>
                  <div className="space-y-2">{groupedWallets.daily.map(renderWalletRow)}</div>
                </div>
              )}

              {/* Group B: Savings / Investment Accounts */}
              {groupedWallets.savings.length > 0 && (
                <div className="space-y-2 pt-1">
                  <p className="text-[11px] font-semibold text-[var(--accent-safe)]">
                    {pick("Đầu tư / Tích lũy", "Savings & Investing")}
                  </p>
                  <div className="space-y-2">{groupedWallets.savings.map(renderWalletRow)}</div>
                </div>
              )}

              {/* Group C: Occasional Trip / Home Country Wallets */}
              {groupedWallets.occasional.length > 0 && (
                <div className="space-y-2 pt-1" data-testid="occasional-wallets-group">
                  <div className="flex items-center justify-between gap-2">
                    <p className="text-[11px] font-semibold text-[var(--accent-warn)]">
                      {pick("Ví phụ / Khi về VN & Du lịch", "Secondary / Trips & Home Country")}
                    </p>
                  </div>
                  <p className="text-[11px] leading-relaxed text-[var(--fg-muted)]">
                    {pick(
                      "Được tách khỏi mức trung bình chi tiêu hàng tháng ở nơi sống chính và tự thu gọn khi không phát sinh giao dịch mới.",
                      "Kept separate from everyday monthly averages and folded neatly when quiet."
                    )}
                  </p>
                  <div className="space-y-2">{groupedWallets.occasional.map(renderWalletRow)}</div>
                </div>
              )}

              {/* Coverage Gap Gentle Prompts */}
              {(analysis.coverage_gaps ?? []).length > 0 && (
                <div
                  data-testid="coverage-gaps-box"
                  className="space-y-1.5 rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-3"
                >
                  <div className="flex items-center gap-1.5 text-[11px] font-semibold text-[var(--fg-primary)]">
                    <Layers className="h-3.5 w-3.5 text-[var(--accent-warn)]" />
                    <span>{pick("Gợi ý bổ sung cho đủ bức tranh", "Optional statements to complete the picture")}</span>
                  </div>
                  {(analysis.coverage_gaps ?? []).map((gap, idx) => (
                    <p key={idx} className="text-[11px] leading-relaxed text-[var(--fg-secondary)]">
                      • {lang === "vi" ? gap.message_vi : gap.message_en}
                    </p>
                  ))}
                </div>
              )}

              {/* Multi-Wave Merge Button (`merge_analysis_id`) */}
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={mergingWave || confirming}
                onClick={() => mergeFileInputRef.current?.click()}
                data-testid="onboarding-merge-more-btn"
                className="w-full border-dashed text-xs font-medium"
              >
                {mergingWave ? (
                  <>
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    {pick("Đang đọc & gộp thêm dữ liệu...", "Reading & merging wave...")}
                  </>
                ) : (
                  <>
                    <Upload className="h-3.5 w-3.5" />
                    {pick("+ Tải gộp thêm ảnh / sao kê", "+ Merge more screenshots / statements")}
                  </>
                )}
              </Button>

              {/* Quick-add wallet chips */}
              <div className="flex flex-wrap gap-1.5">
                {QUICK_WALLET_PRESETS.filter(
                  (preset) =>
                    !wallets.some(
                      (w) => w.institution.toLowerCase() === preset.institution.toLowerCase()
                    )
                ).map((preset) => (
                  <button
                    key={preset.id}
                    type="button"
                    onClick={() => handleAddQuickWallet(preset)}
                    className="inline-flex min-h-[44px] items-center gap-1 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3 text-[11px] font-medium text-[var(--fg-secondary)] hover:border-[var(--border-strong)] hover:text-[var(--fg-primary)]"
                  >
                    <Plus className="h-3 w-3" />
                    {lang === "vi" ? preset.labelVi : preset.labelEn}
                  </button>
                ))}
              </div>
            </div>

            {/* BLOCK 3: Monthly Fixed Bills & Family Commitments */}
            <div className="space-y-3 rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3.5">
              <div className="flex items-center justify-between gap-2">
                <span className="micro-label">
                  {pick("03 · KHOẢN CỐ ĐỊNH & GIA ĐÌNH", "03 · FIXED BILLS & FAMILY")}
                </span>
                <span className="money-num text-xs font-semibold text-[var(--fg-primary)]">
                  {formatMoney(livePlan.fixedTotalBase, baseCurrency)}
                </span>
              </div>

              {obligations.length === 0 ? (
                <p className="text-xs text-[var(--fg-muted)]">
                  {pick(
                    "Chưa phát hiện khoản cố định nào — bạn có thể thêm tiền nhà, điện thoại hoặc gửi gia đình nếu muốn.",
                    "No fixed bills detected yet — add rent, phone, or family support if helpful."
                  )}
                </p>
              ) : (
                <div className="space-y-2">
                  {obligations.map((ob) => (
                    <div
                      key={ob.id}
                      data-testid="detected-obligation-row"
                      className={cn(
                        "flex flex-wrap items-center gap-2 rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] p-2 transition-opacity",
                        !ob.enabled && "opacity-55"
                      )}
                    >
                      <button
                        type="button"
                        role="switch"
                        aria-checked={ob.enabled}
                        onClick={() =>
                          setObligations((prev) =>
                            prev.map((item) =>
                              item.id === ob.id ? { ...item, enabled: !item.enabled } : item
                            )
                          )
                        }
                        aria-label={pick(`Bật/tắt ${ob.name}`, `Toggle ${ob.name}`)}
                        className={cn(
                          "flex min-h-[44px] min-w-[44px] shrink-0 items-center justify-center rounded-full border transition-colors",
                          ob.enabled
                            ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                            : "border-[var(--border-hairline)] bg-[var(--bg-elevated)] text-[var(--fg-muted)]"
                        )}
                      >
                        <Check className="h-4 w-4" />
                      </button>

                      <div className="min-w-[110px] flex-1">
                        <Input
                          value={ob.name}
                          onChange={(e) =>
                            setObligations((prev) =>
                              prev.map((item) =>
                                item.id === ob.id ? { ...item, name: e.target.value } : item
                              )
                            )
                          }
                          aria-label={pick("Tên khoản cố định", "Fixed bill name")}
                          className="h-10 border-transparent bg-transparent px-1.5 text-xs font-medium focus:border-[var(--border-hairline)] focus:bg-[var(--bg-elevated)]"
                        />
                      </div>

                      <button
                        type="button"
                        onClick={() =>
                          setObligations((prev) =>
                            prev.map((item) =>
                              item.id === ob.id
                                ? { ...item, currency: cycleWalletCurrency(item.currency) }
                                : item
                            )
                          )
                        }
                        className="flex min-h-[44px] shrink-0 items-center rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-2 font-mono text-[11px] text-[var(--fg-secondary)]"
                      >
                        {ob.currency}
                      </button>

                      <div className="w-[104px] shrink-0">
                        <Input
                          inputMode="numeric"
                          value={ob.amountRaw}
                          onChange={(e) => {
                            const cleaned = e.target.value.replace(/[^\d.,]/g, "");
                            setObligations((prev) =>
                              prev.map((item) =>
                                item.id === ob.id ? { ...item, amountRaw: cleaned } : item
                              )
                            );
                          }}
                          aria-label={pick(`Số tiền ${ob.name}`, `${ob.name} amount`)}
                          className="font-mono text-right text-xs tabular-nums"
                        />
                      </div>
                    </div>
                  ))}
                </div>
              )}

              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={handleAddCustomObligation}
                data-testid="add-fixed-bill-btn"
                className="w-full text-xs font-medium"
              >
                <Plus className="h-3.5 w-3.5" />
                {pick("Thêm khoản cố định", "Add fixed bill")}
              </Button>
            </div>

            {/* BLOCK 4: Calm Spending Insights */}
            {analysis.insights.length > 0 && (
              <div
                data-testid="onboarding-insights-block"
                className="space-y-2 rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3.5"
              >
                <span className="micro-label">
                  {pick("04 · THÓI QUEN NỔI BẬT", "04 · SPENDING INSIGHTS")}
                </span>
                <div className="space-y-1.5">
                  {analysis.insights.map((ins, idx) => (
                    <div
                      key={idx}
                      className="flex items-start gap-2 rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3 py-2 text-xs leading-relaxed text-[var(--fg-primary)]"
                    >
                      <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-[var(--accent-safe)]" />
                      <span>{lang === "vi" ? ins.text_vi : ins.text_en}</span>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* BLOCK 5: Calibrated Savings Plan */}
            <div className="space-y-3 rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3.5">
              <div className="flex items-center justify-between gap-2">
                <span className="micro-label">
                  {livePlan.hasActiveAutoSavings
                    ? pick("05 · TIẾT KIỆM THÊM (NGOÀI KHOẢN ĐANG CHẠY)", "05 · EXTRA SAVINGS PACE")
                    : pick("05 · MỤC TIÊU TIẾT KIỆM", "05 · SAVINGS PLAN")}
                </span>
                <span className="money-num text-xs font-semibold text-[var(--fg-primary)]">
                  {formatMoney(livePlan.totalSavingsTarget, baseCurrency)}
                  <span className="font-sans font-normal text-[var(--fg-muted)]">
                    {pick("/tháng", "/mo")}
                  </span>
                </span>
              </div>

              {livePlan.hasActiveAutoSavings && (
                <p className="text-[11px] leading-relaxed text-[var(--fg-secondary)]">
                  {pick("AnFlow đã ghi nhận ", "AnFlow already counts your ")}
                  <span className="money-num font-semibold text-[var(--accent-safe)]">
                    {formatMoney(livePlan.observedAuto, baseCurrency)}
                  </span>
                  {pick(
                    "/tháng đang tự đầu tư/tiết kiệm — bạn có thể giữ nguyên mức này hoặc thêm nhẹ tùy thoải mái.",
                    "/mo in active auto-investing/savings — keep this steady pace or add a light buffer."
                  )}
                </p>
              )}

              <div className="grid grid-cols-3 gap-1.5">
                {livePlan.computedPresets.map((p) => {
                  const isSelected = selectedPreset === p.key;
                  return (
                    <button
                      key={p.key}
                      type="button"
                      onClick={() => setSelectedPreset(p.key)}
                      data-testid={`savings-preset-${p.key}`}
                      className={cn(
                        "flex min-h-[72px] flex-col items-start justify-between gap-1.5 rounded-[12px] border px-2.5 py-2 text-left transition-colors",
                        isSelected
                          ? "border-[var(--fg-primary)] bg-[var(--fg-primary)] text-[var(--bg-canvas)]"
                          : "border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--fg-primary)] hover:border-[var(--border-strong)]"
                      )}
                    >
                      <div className="flex w-full items-start justify-between gap-1">
                        <span className="text-[11px] font-semibold leading-tight">
                          {lang === "vi" ? p.labelVi : p.labelEn}
                        </span>
                        {p.recommended && (
                          <span
                            className="mt-1 h-1.5 w-1.5 shrink-0 rounded-full bg-[var(--accent-safe)]"
                            title={pick("Gợi ý", "Suggested")}
                          />
                        )}
                      </div>
                      <span
                        className={cn(
                          "money-num text-xs font-medium",
                          isSelected ? "opacity-90" : "text-[var(--fg-secondary)]"
                        )}
                      >
                        {livePlan.hasActiveAutoSavings && p.key === "maintain_current"
                          ? formatMoney(p.totalTarget, baseCurrency, { compact: true })
                          : livePlan.hasActiveAutoSavings
                            ? `+${formatMoney(p.extraTarget, baseCurrency, { compact: true })}`
                            : formatMoney(p.totalTarget, baseCurrency, { compact: true })}
                      </span>
                    </button>
                  );
                })}
              </div>

              <div className="flex items-center gap-2">
                <label
                  htmlFor="onboarding-custom-savings"
                  className="shrink-0 text-[11px] font-medium text-[var(--fg-secondary)]"
                >
                  {livePlan.hasActiveAutoSavings
                    ? pick("Tiết kiệm thêm tùy chọn:", "Custom extra:")
                    : pick("Hoặc tự nhập:", "Or custom:")}
                </label>
                <Input
                  id="onboarding-custom-savings"
                  inputMode="numeric"
                  value={selectedPreset === "custom" ? customSavingsRaw : ""}
                  onFocus={() => {
                    if (selectedPreset !== "custom") {
                      setCustomSavingsRaw(formatInputInitial(livePlan.extraSavingsTarget));
                      setSelectedPreset("custom");
                    }
                  }}
                  onChange={(e) => {
                    setSelectedPreset("custom");
                    setCustomSavingsRaw(e.target.value.replace(/[^\d.,]/g, ""));
                  }}
                  placeholder={formatMoney(livePlan.extraSavingsTarget, baseCurrency)}
                  className="h-10 font-mono text-xs tabular-nums bg-[var(--bg-surface)]"
                />
              </div>
            </div>

            {/* BLOCK 6: Calm Low-Effort Maintenance Rhythm */}
            <div
              data-testid="onboarding-maintenance-tips"
              className="space-y-2 rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3.5"
            >
              <span className="micro-label">
                {pick("DUY TRÌ NHẸ NHÀNG MỖI TUẦN", "EFFORTLESS UPKEEP TIPS")}
              </span>
              <div className="space-y-2 text-xs text-[var(--fg-secondary)]">
                {analysis.supports_email_autoforward_banks.length > 0 && (
                  <div className="flex items-start gap-2">
                    <Mail className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[var(--accent-safe)]" />
                    <span>
                      {pick("Email tự động 100% cho ", "100% automatic email forwarding for ")}
                      <span className="font-semibold text-[var(--fg-primary)]">
                        {analysis.supports_email_autoforward_banks.join(", ")}
                      </span>
                      {pick(" (bật 1 lần ở mục Trợ lý AI).", " (quick one-time setup in Analyst).")}
                    </span>
                  </div>
                )}
                {manualWalletsForTip.length > 0 && (
                  <div className="flex items-start gap-2">
                    <FileSpreadsheet className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[var(--fg-secondary)]" />
                    <span>
                      {pick("Với ", "For ")}
                      <span className="font-semibold text-[var(--fg-primary)]">
                        {manualWalletsForTip.join(", ")}
                      </span>
                      {pick(
                        ": mỗi tuần chỉ cần tải sao kê hoặc chọn nhiều ảnh lịch sử 1 lượt.",
                        ": drop a weekly CSV/Excel or pick multiple history screenshots in one tap."
                      )}
                    </span>
                  </div>
                )}
                <div className="flex items-start gap-2">
                  <Scale className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[var(--fg-secondary)]" />
                  <span>
                    {pick(
                      "Lệch tiền mặt lặt vặt? Chạm Cập nhật số dư trong 3 giây — không cần nhớ từng khoản nhỏ.",
                      "Small cash drift? Tap Update Balance in 3 seconds — no need to chase every coin."
                    )}
                  </span>
                </div>
              </div>
            </div>

            {/* Historical Transactions Import Toggle */}
            {analysis.transactions_count > 0 && (
              <div
                data-testid="onboarding-import-block"
                className="rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3.5 space-y-2.5"
              >
                <button
                  type="button"
                  role="switch"
                  aria-checked={importHistory}
                  onClick={() => setImportHistory((prev) => !prev)}
                  data-testid="onboarding-import-toggle"
                  className="flex min-h-[44px] w-full items-center justify-between gap-3 text-left"
                >
                  <div className="min-w-0">
                    <p className="text-xs font-semibold text-[var(--fg-primary)]">
                      {pick(
                        `Lưu kèm ${analysis.transactions_count} giao dịch lịch sử vào sổ chi tiêu (tự khử trùng)`,
                        `Import ${analysis.transactions_count} past transactions into your ledger (auto-deduplicated)`
                      )}
                    </p>
                    <p className="mt-0.5 text-[11px] text-[var(--fg-muted)]">
                      {pick(
                        "Áp dụng ngay các lựa chọn bạn vừa chốt cho cả lịch sử lẫn tương lai.",
                        "Applies your choices immediately to both your history and future entries."
                      )}
                    </p>
                  </div>
                  <div
                    className={cn(
                      "flex h-6 w-11 shrink-0 items-center rounded-full p-0.5 transition-colors",
                      importHistory ? "bg-[var(--accent-safe)]" : "bg-[var(--border-strong)]"
                    )}
                  >
                    <span
                      className={cn(
                        "h-5 w-5 rounded-full bg-white transition-transform",
                        importHistory ? "translate-x-5" : "translate-x-0"
                      )}
                    />
                  </div>
                </button>

                {importHistory && analysis.sample_transactions.length > 0 && (
                  <div className="divide-y divide-[var(--border-hairline)] rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-surface)]">
                    {analysis.sample_transactions.slice(0, 3).map((tx, i) => (
                      <div
                        key={i}
                        className="flex items-center justify-between gap-2 px-3 py-2 text-xs"
                      >
                        <span className="truncate text-[var(--fg-secondary)]">
                          {tx.merchant}
                        </span>
                        <span className="money-num shrink-0 font-medium text-[var(--fg-primary)]">
                          {formatMoney(tx.amount, tx.currency)}
                        </span>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}

            {/* Optional Save Account Email Box (Guest users only) */}
            {isGuest && (
              <div className="space-y-2.5 rounded-[14px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3.5">
                <label
                  htmlFor="onboarding-claim-email"
                  className="block text-xs font-semibold text-[var(--fg-primary)]"
                >
                  {pick("Lưu sổ chi tiêu lâu dài (tùy chọn)", "Save your ledger long-term (optional)")}
                </label>
                <Input
                  id="onboarding-claim-email"
                  type="email"
                  value={claimEmail}
                  onChange={(e) => {
                    setClaimEmail(e.target.value);
                    setConflictEmail(null);
                  }}
                  data-testid="onboarding-claim-email-input"
                  placeholder={pick(
                    "Nhập email để lưu sổ lâu dài (hoặc để trống để dùng thử trước)",
                    "Enter email to save long-term (or leave blank to try first)"
                  )}
                  className="bg-[var(--bg-surface)] text-sm"
                />

                {conflictEmail && (
                  <div
                    data-testid="email-conflict-recovery-box"
                    className="space-y-2.5 rounded-[12px] border border-[var(--accent-warn)]/40 bg-[var(--accent-warn-soft)] p-3"
                  >
                    <p className="text-xs font-medium text-[var(--accent-warn)]">
                      {pick(
                        `Email ${conflictEmail} đã có tài khoản AnFlow.`,
                        `${conflictEmail} already belongs to an existing AnFlow account.`
                      )}
                    </p>
                    {analysis.transactions_count > 0 && (
                      <label className="flex min-h-[36px] cursor-pointer items-center gap-2 text-xs text-[var(--fg-primary)]">
                        <input
                          type="checkbox"
                          checked={transferOnSwitch}
                          onChange={(e) => setTransferOnSwitch(e.target.checked)}
                          className="h-4 w-4 rounded border-[var(--border-strong)]"
                        />
                        <span>
                          {pick(
                            `Kèm nhập ${analysis.transactions_count} giao dịch vừa tải lên vào tài khoản này`,
                            `Also import the ${analysis.transactions_count} newly uploaded transactions`
                          )}
                        </span>
                      </label>
                    )}
                    <Button
                      type="button"
                      size="sm"
                      disabled={switchingAccount}
                      onClick={() => void handleSwitchToExistingAccount()}
                      data-testid="switch-existing-account-btn"
                      className="w-full text-xs font-semibold"
                    >
                      {switchingAccount
                        ? pick("Đang mở tài khoản...", "Signing in...")
                        : pick(
                            "Email này đã có tài khoản · Đăng nhập ngay",
                            "Account exists · Sign in now"
                          )}
                    </Button>
                  </div>
                )}
              </div>
            )}

            {error && (
              <div className="flex items-start gap-2 rounded-[12px] border border-[var(--accent-warn)]/40 bg-[var(--accent-warn-soft)] px-3.5 py-2.5 text-xs text-[var(--accent-warn)]">
                <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
                <span>{error}</span>
              </div>
            )}

            {/* Step 3 Action Footer */}
            <div className="flex items-center gap-2.5 pt-1">
              <Button
                type="button"
                variant="outline"
                size="lg"
                disabled={confirming || switchingAccount || mergingWave}
                onClick={() => setStep(hasClarifications ? 2 : 1)}
                className="shrink-0 px-3.5 text-xs font-medium"
              >
                <ArrowLeft className="h-4 w-4" />
                {pick("Quay lại", "Back")}
              </Button>
              <Button
                type="button"
                size="lg"
                disabled={confirming || switchingAccount || mergingWave}
                onClick={() => void handleConfirmSetup()}
                data-testid="onboarding-confirm-btn"
                className="flex-1 justify-between px-5 text-sm font-semibold"
              >
                <span>
                  {confirming
                    ? pick("Đang lưu sổ chi tiêu...", "Setting up your ledger...")
                    : pick("Xác nhận & Bắt đầu", "Confirm & Start")}
                </span>
                <ArrowRight className="h-4 w-4" />
              </Button>
            </div>
          </div>
        )}
      </div>
    </section>
  );
}
