"""General Zengin (JP) & VietQR (VN) Transaction Descriptor Normalization.

Pure deterministic ($0) text normalization with ZERO hardcoded personal PII:
- NFKC normalization (full-width Latin/digits, half-width Katakana -> canonical Unicode).
- Rejoins line-wrapped broken words (`MOBI\\nLE P` -> `MOBILE P`, `AMAZ\\nON. C` -> `AMAZON.C`).
- Collapses single-spaced Zengin Latin characters (`O C T O P U S` -> `OCTOPUS`,
  `R T K` -> `RTK`, `P O V O   C H A` -> `POVO CHA`).
- Separates bank rail prefix (`デビット1`, `口座振替4`, `振込IB1`, `D現金還元`) and 6-digit
  approval code from `core_merchant`.
- Normalizes Zengin Katakana (`シヨウケン` -> `ショウケン`/`証券`,
  `コミユニケーシヨンス` -> `コミュニケーションズ`, `ペイペイ` -> `PayPay`).
- Cleans Vietnamese bank / VietQR titles (`Tới:` prefix, boilerplate `<Sender> chuyen tien QR`,
  header account number masking, `HKD PK` / `PK CK` medical entity detection).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

# Broken line-wrap between adjacent uppercase Latin/digit/dot tokens or Katakana characters
_BROKEN_LATIN_WRAP_RE = re.compile(r"([A-Z0-9.])\s*\n\s*([A-Z0-9.])")
_BROKEN_KANA_WRAP_RE = re.compile(r"([\u30A0-\u30FF])\s*\n\s*([\u30A0-\u30FF])")

# 3+ single Latin chars/dots separated by single spaces (`O C T O P U S`, `A M A Z O N . C`)
# Stops at double spaces (`  `) so distinct words like `P O V O   C H A` become `POVO CHA`!
_SPACED_LATIN_RUN_RE = re.compile(
    r"(?<![A-Za-z0-9])([A-Z0-9](?: [A-Z0-9.]){2,})(?![A-Za-z0-9])"
)
# Also collapse 2-letter single-spaced runs at word boundaries when surrounded by Zengin context
_SPACED_2CHAR_RUN_RE = re.compile(r"(?:^|(?<=  ))([A-Z]) ([A-Z])(?=$|  )")

# Optional leading MM/DD date echo inside bank web descriptions (e.g. `11/16口座振替4...`)
_LEADING_DATE_ECHO_RE = re.compile(r"^\s*\d{1,2}/\d{1,2}\s*")

# Japanese Zengin rail prefix + optional pipe separator + optional 6-digit debit approval code
_ZENGIN_RAIL_PREFIX_RE = re.compile(
    r"^\s*(?P<rail>"
    r"デビット\s*\d?|"
    r"口座振替\s*\d?|"
    r"自動振替\s*\d?|"
    r"自振\s*\d?|"
    r"振込\s*(?:IB|ＩＢ)?\s*\d?|"
    r"振替\s*\d?|"
    r"D現金還元|"
    r"現金還元|"
    r"カード\s*\d?|"
    r"引落\s*\d?"
    r")\s*(?:[|｜]\s*)?(?P<rest>.*)$",
    re.IGNORECASE,
)

_LEADING_6DIGIT_CODE_RE = re.compile(r"^\s*(?P<code>\d{6})\s*(?P<rest>[^\d\s].*)$")
# Also handle space-separated 6 digits before collapsing (e.g., `2 8 0 0 3 6` or `7 6 1 3 7 0`)
_SPACED_6DIGIT_RE = re.compile(r"(?<!\d)(\d)\s+(\d)\s+(\d)\s+(\d)\s+(\d)\s+(\d)(?!\d)")

# Hyphen/minus/dash variants used by Japanese bank Zengin PDFs/feeds in place of Katakana
# prolonged vowel mark `ー` (U+30FC), including Unicode MINUS SIGN `−` (U+2212) extracted by
# MUFG PDFs (e.g. `デイコミユニケ−シヨンス`, `ラクテンカ−ドサ−ビ`, `ＰＡＹＰＡＹカ−ド`).
# Excludes moraic nasal `ン` (U+30F3) and small `ッ` (U+30C3) so `セブン-イレブン` stays intact.
_KANA_PROLONGED_HYPHEN_RE = re.compile(
    r"(?<=[\u30A1-\u30C2\u30C4-\u30F2\u30F4-\u30FA])[-‐‑‒–—―−─━－ｰ]+"
)

# Zengin uppercase-only Katakana -> standard Katakana phonetic rules (general Japanese orthography)
_ZENGIN_KANA_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    ("シヨウケン", "ショウケン"),
    ("デイコミユニケーシヨンス", "ディコミュニケーションズ"),
    ("デイコミユニケーシヨンズ", "ディコミュニケーションズ"),
    ("コミユニケーシヨンス", "コミュニケーションズ"),
    ("コミユニケーシヨンズ", "コミュニケーションズ"),
    ("コミユニケーシヨン", "コミュニケーション"),
    ("カードサービ", "カードサービス"),
    ("チヤージ", "チャージ"),
    ("キユウヨ", "キュウヨ"),
    ("キヤツシユ", "キャッシュ"),
    ("シヨツピング", "ショッピング"),
    ("シヨツプ", "ショップ"),
    ("ネツト", "ネット"),
    ("クリニツク", "クリニック"),
    ("フアミリ", "ファミリ"),
    ("デイジタル", "デジタル"),
    ("デイ", "ディ"),
    ("テイ", "ティ"),
    ("フア", "ファ"),
    ("シヨ", "ショ"),
    ("シヤ", "シャ"),
    ("シユ", "シュ"),
    ("チヤ", "チャ"),
    ("チユ", "チュ"),
    ("チヨ", "チョ"),
    ("キヤ", "キャ"),
    ("キユ", "キュ"),
    ("キヨ", "キョ"),
    ("ミユ", "ミュ"),
    ("リユ", "リュ"),
    ("リヨ", "リョ"),
    ("ニユ", "ニュ"),
    ("ビユ", "ビュ"),
)

# Canonical brand/domain token expansions for matching (preserves display while aiding matching)
_ZENGIN_CANONICAL_ALIASES: tuple[tuple[str, str], ...] = (
    ("ショウケン", "証券"),
    ("ペイペイ", "PayPay"),
    ("ディコミュニケーションズ", "DCOM ディコミュニケーションズ"),
    ("ラクテン", "楽天"),
)

# Vietnamese VietQR & bank transfer cleanup regexes
_VN_TOI_PREFIX_RE = re.compile(r"^\s*(?:tới|toi|đến|den|to)\s*[:：]\s*", re.IGNORECASE)
_VN_QR_BOILERPLATE_RE = re.compile(
    r"(?:"
    r"[A-Za-zÀ-ỹ\s]{2,40}\s+chuyen\s+tien(?:\s+nhanh)?(?:\s+qua)?\s+qr\b|"
    r"\bchuyen\s+tien\s+nhanh\s+qua\s+qr\b|"
    r"\bthanh\s+toan\s+qr\b|"
    r"\bphi\d*giaodichqr\b|"
    r"\bchuyen\s+tien\s+qr\b"
    r")",
    re.IGNORECASE,
)
# Vietnam interbank routing tails carrying raw account numbers/aliases (PII defense)
_VN_INTERBANK_ROUTING_RE = re.compile(
    r"(?:MBVCB\.\d[\dA-Za-z.\s]*?chuyen\s+tien\.?|"
    r"CT\s+tu\s+\d{8,16}\b[^\n]*)",
    re.IGNORECASE,
)
# Unlabeled 10-14 digit bank account number (with optional space/dash grouping like `0000 1234 567`)
_VN_HEADER_ACCOUNT_RE = re.compile(r"(?<!\d)\d{3,4}(?:[\s-]\d{3,4}){2,3}(?!\d)|\b\d{10,14}\b")
_VN_MEDICAL_ENTITY_RE = re.compile(
    r"(?:\bhkd\s+pk\b|\bpk\s+ck\b|\bphong\s+kham\b|\bphòng\s+khám\b|"
    r"\bnha\s+khoa\b|\bbenh\s+vien\b|\bbệnh\s+viện\b|\bda\s+lieu\b|\bda\s+liễu\b)",
    re.IGNORECASE,
)


@dataclass(slots=True)
class ZenginParseResult:
    """Structured result of normalizing a Japanese Zengin / bank descriptor."""

    original_nfkc: str
    rail_prefix: str | None
    raw_ref_code: str | None
    core_merchant: str
    normalized_for_matching: str


def normalize_zengin_kana(text: str) -> str:
    """Convert Zengin uppercase-only Katakana (and hyphen prolonged vowels) to standard Katakana."""
    out = unicodedata.normalize("NFKC", text or "")
    out = _KANA_PROLONGED_HYPHEN_RE.sub("ー", out)
    for src, dst in _ZENGIN_KANA_REPLACEMENTS:
        if src in out:
            out = out.replace(src, dst)
    return out


def _collapse_spaced_zengin_tokens(text: str) -> str:
    """Rejoin broken line-wraps & single-spaced Zengin ASCII tokens without hardcoding brands."""
    out = text
    # 1. Join line breaks inside wrapped words (`MOBI\nLE P` -> `MOBILE P`, `AMAZ\nON. C`)
    out = _BROKEN_LATIN_WRAP_RE.sub(r"\1\2", out)
    out = _BROKEN_KANA_WRAP_RE.sub(r"\1\2", out)
    out = out.replace("\n", " ")

    # 2. Collapse space-separated 6-digit approval codes (`2 8 0 0 3 6` -> `280036`)
    out = _SPACED_6DIGIT_RE.sub(lambda m: "".join(m.groups()), out)

    # 3. Collapse runs of 3+ single uppercase chars separated by single space (`O C T O P U S`)
    def _join_run(match: re.Match[str]) -> str:
        return match.group(1).replace(" ", "")

    out = _SPACED_LATIN_RUN_RE.sub(_join_run, out)
    out = _SPACED_2CHAR_RUN_RE.sub(r"\1\2", out)

    # 4. Fix residual dot-space in domains (`AMAZON. C` -> `AMAZON.C`)
    out = re.sub(r"([A-Z]{2,})\.\s+([A-Z])\b", r"\1.\2", out)
    # 5. Fix common single-letter split at end of wrapped 2-char token (`POVO CH A` -> `POVO CHA`,
    #    `SMART S U` -> `SMART SU`) when preceded by >= 3-letter uppercase word
    out = re.sub(r"\b([A-Z]{3,})\s+([A-Z]{1,2})\s+([A-Z])\b", r"\1 \2\3", out)
    # Collapse `MOBI LE P` (4+2+1) -> `MOBILE P` when first part is 3-4 letters + 2 letters
    out = re.sub(r"\b([A-Z]{3,4})\s+([A-Z]{2})\s+([A-Z])\b", r"\1\2 \3", out)
    return re.sub(r"\s+", " ", out).strip()


def normalize_zengin_descriptor(text: str) -> ZenginParseResult:
    """Normalize any Japanese Zengin / MUFG / SMBC bank descriptor into clean components."""
    nfkc = unicodedata.normalize("NFKC", text or "").strip()
    # Strip optional leading `MM/DD` date echo before rail extraction
    without_date = _LEADING_DATE_ECHO_RE.sub("", nfkc, count=1)

    rail_prefix: str | None = None
    raw_ref_code: str | None = None
    core = without_date

    # Extract rail prefix BEFORE collapsing 6-digit codes so `デビット1 7 6 1 3 7 0` keeps `1`
    # on the rail prefix and cleanly isolates the 6-digit approval code `761370`!
    rail_m = _ZENGIN_RAIL_PREFIX_RE.match(core)
    if rail_m:
        rail_prefix = re.sub(r"\s+", "", rail_m.group("rail"))
        rest = rail_m.group("rest").strip(" |｜")
        core = rest or rail_prefix

    core = _collapse_spaced_zengin_tokens(core)

    # Re-check rail prefix in case line-wrap or spacing split it before collapsing
    if rail_prefix is None:
        rail_m2 = _ZENGIN_RAIL_PREFIX_RE.match(core)
        if rail_m2:
            rail_prefix = re.sub(r"\s+", "", rail_m2.group("rail"))
            rest2 = rail_m2.group("rest").strip(" |｜")
            core = rest2 or rail_prefix

    code_m = _LEADING_6DIGIT_CODE_RE.match(core)
    if code_m:
        raw_ref_code = code_m.group("code")
        core = code_m.group("rest").strip()

    # Normalize spacing around leading parens (`AP (ラクテン...` -> `AP(ラクテン...`)
    core_clean = re.sub(r"\s+\(", "(", re.sub(r"\s+", " ", core)).strip()
    kana_norm = normalize_zengin_kana(core_clean)

    # Build expanded matching string (with canonical aliases appended when triggered)
    match_str = kana_norm
    for tok, alias in _ZENGIN_CANONICAL_ALIASES:
        if tok in match_str and alias not in match_str:
            match_str = f"{match_str} {alias}"

    return ZenginParseResult(
        original_nfkc=nfkc,
        rail_prefix=rail_prefix,
        raw_ref_code=raw_ref_code,
        core_merchant=core_clean or _collapse_spaced_zengin_tokens(nfkc) or nfkc,
        normalized_for_matching=re.sub(r"\s+", " ", match_str).strip(),
    )


def mask_header_account_numbers(text: str) -> str:
    """Mask unlabeled 10-14 digit bank account numbers from app title bars or hints."""
    if not text:
        return ""
    return _VN_HEADER_ACCOUNT_RE.sub("[BANK_ACCOUNT]", text).strip()


def clean_vietqr_description(
    merchant: str,
    note: str | None = None,
) -> tuple[str, str | None, str | None]:
    """Clean Vietnamese bank / VietQR counterparty title and default transfer memo.

    Returns `(clean_merchant, clean_note, inferred_category_hint)`:
    - Strips `Tới:` prefix so the actual business/recipient name is the merchant.
    - Strips default `<Sender Name> chuyen tien QR` boilerplate to protect sender PII
      and keep `category_memory` keys clean.
    - Detects Vietnamese medical business prefixes (`HKD PK`, `PK CK`, `PHONG KHAM`) ->
      `health_medical`.
    """
    raw_m = unicodedata.normalize("NFKC", merchant or "").strip()
    raw_n = unicodedata.normalize("NFKC", note or "").strip() if note else ""

    # If the title itself contains newline-separated memo lines, split first
    if "\n" in raw_m:
        lines = [ln.strip() for ln in raw_m.splitlines() if ln.strip()]
        kept_lines: list[str] = []
        memo_lines: list[str] = []
        for ln in lines:
            if _VN_QR_BOILERPLATE_RE.search(ln):
                memo_lines.append(ln)
            else:
                kept_lines.append(ln)
        raw_m = " ".join(kept_lines).strip() or lines[0]
        if memo_lines and not raw_n:
            raw_n = " ".join(memo_lines)

    # Strip `Tới:` / `To:` prefix
    cleaned_m = _VN_TOI_PREFIX_RE.sub("", raw_m).strip()

    # Strip boilerplate `<Sender Name> chuyen tien QR` and interbank routing PII
    cleaned_m = _VN_QR_BOILERPLATE_RE.sub("", cleaned_m).strip(" .,-|")
    cleaned_n = _VN_INTERBANK_ROUTING_RE.sub("", raw_n) if raw_n else ""
    cleaned_n = _VN_QR_BOILERPLATE_RE.sub("", cleaned_n).strip(" .,-|") if cleaned_n else ""

    # Mask any raw 10-14 digit account numbers embedded in bank transfer strings
    cleaned_m = _VN_HEADER_ACCOUNT_RE.sub("[BANK_ACCOUNT]", cleaned_m)
    cleaned_n = _VN_HEADER_ACCOUNT_RE.sub("[BANK_ACCOUNT]", cleaned_n) if cleaned_n else ""

    cleaned_m = re.sub(r"\s+", " ", cleaned_m).strip(" .")
    cleaned_n_opt = re.sub(r"\s+", " ", cleaned_n).strip() or None

    if not cleaned_m:
        cleaned_m = re.sub(r"\s+", " ", _VN_TOI_PREFIX_RE.sub("", raw_m)).strip(" .") or "Transfer"

    cat_hint: str | None = None
    if _VN_MEDICAL_ENTITY_RE.search(cleaned_m):
        cat_hint = "health_medical"

    return cleaned_m, cleaned_n_opt, cat_hint
