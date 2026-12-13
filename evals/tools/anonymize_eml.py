"""Format-Preserving Real-World `.eml` Anonymizer & Zero-PII Leak Verifier.

Reads raw `.eml` files from gitignored `evals/datasets/raw_staging/`, decodes Japanese &
Vietnamese MIME encodings (`ISO-2022-JP`, `cp932`/`Shift-JIS`, `UTF-8`, `base64`,
`quoted-printable`, RFC 2047 `Subject:` headers), preserves 100% of real bank `text/plain`
and/or `text/html` structural layout, and applies deterministic format-preserving
pseudonymization:
- Real names / greetings -> `TARO YAMADA` / `NGUYEN VAN TEST`
- Personal emails -> `test.user@example.invalid`
- Phones -> format-matched synthetic placeholders (`090-0000-0000`, `03-0000-0000`, etc.)
- Account / card / branch / ref IDs -> format-matched tokens (`0000123456`, `****9999`)
- Monetary amounts -> deterministic seeded jitter (+/-17%) preserving exact formatting
- Timestamps -> uniform date shift (`-45 days`) preserving inter-transaction deltas
- Automated Zero-PII Leak Assertion -> aborts non-zero if ANY sensitive token survives.

Usage:
    python -m evals.tools.anonymize_eml \\
        --input evals/datasets/raw_staging/mufg \\
        --output-dir evals/datasets/real_anonymized/mufg \\
        --holdout-dir evals/datasets/private_holdout/mufg \\
        --holdout-indices 5 \\
        --write-ground-truth
"""

from __future__ import annotations

import argparse
import email
import email.header
import email.message
import email.policy
import email.utils
import hashlib
import json
import re
import sys
import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Any, Literal

try:
    from lxml import html as lxml_html
except ImportError:  # pragma: no cover - optional fallback when run outside backend venv
    lxml_html = None  # type: ignore[assignment]

LocaleCode = Literal["ja", "vi", "en"]

# Headers that commonly carry personal recipient email, IP addresses, or relay metadata
_STRIPPED_TRANSPORT_HEADERS: frozenset[str] = frozenset(
    {
        "received",
        "delivered-to",
        "return-path",
        "x-received",
        "x-original-to",
        "x-google-original-from",
        "x-gm-message-state",
        "x-gm-gg",
        "x-gm-features",
        "x-google-smtp-source",
        "x-google-dkim-signature",
        "dkim-signature",
        "domainkey-signature",
        "arc-seal",
        "arc-message-signature",
        "arc-authentication-results",
        "authentication-results",
        "received-spf",
        "reply-to",
        "cc",
        "bcc",
        "x-forwarded-to",
        "x-forwarded-for",
        "x-mailer",
        "user-agent",
    }
)

_SIGNATURE_MIME_TYPES: frozenset[str] = frozenset(
    {
        "application/pkcs7-signature",
        "application/x-pkcs7-signature",
        "application/pgp-signature",
    }
)

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")

# Greeting patterns (explicitly handle both LF and CRLF line endings!)
_JP_GREETING_LINE_RE = re.compile(
    r"(?m)^([ \t\u3000]*)([^\r\n:：]{1,60}?)(様|さま)([ \t\u3000]*)\r?$"
)
_EN_GREETING_LINE_RE = re.compile(
    r"(?im)^([ \t]*)(Dear|Hello|Hi)([ \t]+)([A-Za-z][A-Za-z .'-]{1,48})([,!:]*)([ \t]*)\r?$"
)
_VI_GREETING_LINE_RE = re.compile(
    r"(?im)^([ \t]*)(Kính\s+gửi|Thân\s+gửi|Xin\s+chào|Quý\s+khách)([ \t:：]+)([^\r\n,!]{2,50})([,!]*)\r?$"
)

# Labeled personal names
_LABELED_NAME_RE = re.compile(
    r"(?P<label>"
    r"(?:ご契約者名|お名前|氏名|口座名義(?:人)?|カード名義|振込依頼人(?:名)?|"
    r"account\s+holder|customer\s+name|cardholder(?:\s+name)?|full\s+name|"
    r"chủ\s+tài\s+khoản|họ\s+và\s+tên|họ\s+tên|người\s+chuyển)"
    r"\s*[:：]\s*)"
    r"(?P<val>[^\r\n<>]{2,60})",
    re.IGNORECASE,
)

# Card numbers
_MASKED_CARD_RE = re.compile(
    r"(?<!\d)(?:"
    r"(?P<prefix>\d{4}[\s-])?(?P<mask>(?:[*Xx•●]{4}[\s-]?){2,3})(?P<last4>\d{4})"
    r"|(?P<short_mask>[*Xx•●]{4,12}[\s-]?)(?P<short_last4>\d{4})"
    r")(?!\d)"
)
_FULL_CARD_RE = re.compile(
    r"(?<!\d)(?:4\d{3}|5[1-5]\d{2}|222[1-9]|22[3-9]\d|2[3-6]\d{2}|27[01]\d|2720|"
    r"3[47]\d{2}|35(?:2[89]|[3-8]\d)|6(?:011|5\d{2}))"
    r"(?:[\s-]?\d{4}){2,3}(?:[\s-]?\d{1,3})?(?!\d)"
)

# Bank accounts, branches, reference/receipt IDs, OTP codes, Gov IDs
_BANK_ACCOUNT_RE = re.compile(
    r"(?P<label>"
    r"(?:số\s+tài\s+khoản|tài\s+khoản(?:\s+(?:nguồn|đích|nhận|thanh\s+toán))?|"
    r"số\s+tk|stk|tk\s*(?:nguồn|nhận|số)?|"
    r"account\s*(?:number|no\.?|#)|acct\.?\s*(?:no\.?|#)?|iban|"
    r"口座番号|(?:普通|当座)(?:口座)?\s*(?:番号)?)"
    r"\s*[:：#]?\s*)"
    r"(?P<acct>(?:[A-Z]{2}\d{2}[A-Z0-9]{10,30}|\d[\d\s-]{5,18}\d))",
    re.IGNORECASE,
)

_BRANCH_NAME_RE = re.compile(
    r"(?P<label>(?:支店名?|取扱店|branch(?:\s+name)?|chi\s+nhánh)\s*[:：]\s*)"
    r"(?P<val>[^\r\n<>]{2,40})",
    re.IGNORECASE,
)

_REF_ID_RE = re.compile(
    r"(?P<label>"
    r"(?:受付番号|取引番号|照会番号|承認番号|注文番号|お問合せ番号|管理番号|"
    r"reference\s*(?:id|no\.?|number|#)?|ref\.?\s*(?:no\.?|#)?|order\s*(?:id|no\.?|#)|"
    r"transaction\s*(?:id|no\.?|#)|mã\s+(?:giao\s+dịch|gd|tham\s+chiếu|đơn\s+hàng)|"
    r"(?m:^no))"
    r"(?:[\s\u3000]*[:：#][\s\u3000]*|[\s\u3000]+))"
    r"(?P<val>[A-Za-z0-9][A-Za-z0-9\-_]{5,32})",
    re.IGNORECASE,
)

_OTP_CODE_RE = re.compile(
    r"(?P<label>"
    r"(?:認証コード|ワンタイムパスワード|確認コード|セキュリティコード|"
    r"verification\s+code|one[- ]?time\s+(?:password|passcode|code)|otp(?:\s+code)?|"
    r"mã\s+(?:otp|xác\s+thực|xác\s+nhận|bảo\s+mật))"
    r"(?:[\s\u3000]*(?:は|is|là))?(?:[\s\u3000]*[:：][\s\u3000]*|[\s\u3000]+))"
    r"(?P<code>\d{4,8})",
    re.IGNORECASE,
)

_GOV_ID_RE = re.compile(
    r"(?P<label>(?:cccd|cmnd|căn\s+cước|マイナンバー|個人番号|ssn|social\s+security)"
    r"\s*[:：#]?\s*)"
    r"(?P<val>\d{3}[-\s]?\d{2}[-\s]?\d{4}|\d{9,12})",
    re.IGNORECASE,
)

# Phone numbers (JP / VN / US — format-preserving replacement)
_PHONE_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    # International JP (+81-xx-xxxx-xxxx)
    (
        re.compile(r"(?<!\d)\+81[\s.-]?(?:[789]0|[1-9]\d?)[\s.-]?\d{3,4}[\s.-]?\d{4}(?!\d)"),
        "+81-3-0000-0000",
    ),
    # International VN (+84-xx-xxx-xxxx)
    (
        re.compile(r"(?<!\d)(?:\+84|84)[\s.-]?(?:[235789]\d{1,2})[\s.-]?\d{3}[\s.-]?\d{3,4}(?!\d)"),
        "+84-90-000-0000",
    ),
    # JP Mobile (090/080/070/050)
    (
        re.compile(r"(?<!\d)0(?:[789]0|50)[\s-]\d{4}[\s-]\d{4}(?!\d)"),
        "090-0000-0000",
    ),
    (
        re.compile(r"(?<!\d)0(?:[789]0|50)\d{8}(?!\d)"),
        "09000000000",
    ),
    # JP Toll-free / NaviDial (0120 / 0570 / 0800)
    (
        re.compile(r"(?<!\d)0(?:120|570|800)[\s-]\d{3}[\s-]\d{3,4}(?!\d)"),
        "0570-000-000",
    ),
    # JP Landline (03 / 06 / 045 / 052 / 011 / etc.)
    (
        re.compile(r"(?<!\d)0(?:3|6)[\s-]\d{4}[\s-]\d{4}(?!\d)"),
        "03-0000-0000",
    ),
    (
        re.compile(r"(?<!\d)0[1-9]\d[\s-]\d{3}[\s-]\d{4}(?!\d)"),
        "045-000-0000",
    ),
    # VN Mobile (03x/05x/07x/08x/09x in both 3-3-4 and 4-3-3 formats, e.g. 0912-345-678)
    (
        re.compile(
            r"(?<!\d)0(?:3[2-9]|5[2689]|7[06-9]|8[1-9]|9\d)"
            r"(?:[\s.-]?\d{3}[\s.-]?\d{4}|\d[\s.-]\d{3}[\s.-]\d{3})(?!\d)"
        ),
        "090-000-0000",
    ),
    # US Phone
    (
        re.compile(r"(?<!\d)(?:\+1[\s.-]?)?\([2-9]\d{2}\)[\s.-]?\d{3}[\s.-]?\d{4}(?!\d)"),
        "(202) 555-0000",
    ),
    (
        re.compile(r"(?<!\d)\+1[\s.-]?[2-9]\d{2}[\s.-]\d{3}[\s.-]\d{4}(?!\d)"),
        "+1-202-555-0000",
    ),
    (
        re.compile(r"(?<!\d)[2-9]\d{2}-\d{3}-\d{4}(?!\d)"),
        "202-555-0000",
    ),
)

# Addresses
_LABELED_ADDRESS_RE = re.compile(
    r"(?P<label>"
    r"(?:shipping\s+address|delivery\s+address|billing\s+address|ship\s+to|"
    r"địa\s+chỉ\s+(?:giao\s+hàng|nhận\s+hàng|liên\s+hệ)?|giao\s+đến|nơi\s+nhận|"
    r"お届け先(?:住所)?|配送先(?:住所)?|ご住所|住所)"
    r"\s*[:：]\s*)"
    r"(?P<addr>[^\r\n<>]{6,220})",
    re.IGNORECASE,
)

_JP_PREFECTURES = (
    "北海道|青森県|岩手県|宮城県|秋田県|山形県|福島県|茨城県|栃木県|群馬県|"
    "埼玉県|千葉県|東京都|神奈川県|新潟県|富山県|石川県|福井県|山梨県|長野県|"
    "岐阜県|静岡県|愛知県|三重県|滋賀県|京都府|大阪府|兵庫県|奈良県|和歌山県|"
    "鳥取県|島根県|岡山県|広島県|山口県|徳島県|香川県|愛媛県|高知県|福岡県|"
    "佐賀県|長崎県|熊本県|大分県|宮崎県|鹿児島県|沖縄県"
)
_JP_ADDRESS_RE = re.compile(
    rf"(?:〒\s*\d{{3}}[-ー]\d{{4}}\s*)?"
    rf"(?:{_JP_PREFECTURES})"
    rf"[^\r\n<>]{{2,60}}?(?:\d+[-ー丁目番号\s]*\d+(?:[-ー番号\s]*\d+)?[^\r\n<>]{{0,24}})"
)
_JP_POSTAL_ONLY_RE = re.compile(r"〒\s*\d{3}[-ー]\d{4}")
_VN_ADDRESS_RE = re.compile(
    r"(?:số\s+)?\d{1,4}[A-Za-z]?(?:/\d{1,4})?\s+[^\r\n,]{2,40},\s*"
    r"(?:P\.|Phường|Xã|Thị\s+trấn)[^\r\n,]{2,40},\s*"
    r"(?:Q\.|Quận|Huyện|TP\.|Thành\s+phố)[^\r\n]{2,60}",
    re.IGNORECASE,
)

# Monetary amount patterns for deterministic +/-17% jitter (order matters)
_LABELED_JPY_AMOUNT_RE = re.compile(
    r"(?P<prefix>"
    r"(?:ご利用金額|お引落金額|利用金額|お支払金額|ご請求金額|決済金額|振込金額|お振込金額|金額)"
    r"\s*[（(]\s*円\s*[）)][ \t\u3000]*[:：][ \t\u3000]*[+-]?)"
    r"(?P<num>\d{1,3}(?:,\d{3})+|\d+)"
)
_CURRENCY_PREFIX_AMOUNT_RE = re.compile(
    r"(?P<prefix>(?:¥|￥|US\$|\$|€|£|₫|(?:JPY|VND|VNĐ|USD|EUR|GBP)[ \t]*))[+-]?"
    r"(?P<sign>[+-]?)"
    r"(?P<num>\d{1,3}(?:[.,]\d{3})+(?:\.\d{2})?|\d+(?:\.\d{2})?)"
)
_CURRENCY_SUFFIX_AMOUNT_RE = re.compile(
    r"(?P<sign>[+-]?)(?P<num>\d{1,3}(?:[.,]\d{3})+(?:\.\d{2})?|\d+(?:\.\d{2})?)"
    r"(?P<suffix>[ \t]*(?:円|VNĐ|VND|JPY|USD|EUR|GBP|₫|đ)(?![A-Za-z]))",
    re.IGNORECASE,
)

# Full 4-digit-year dates for uniform shifting (never touches month/day-only holiday notices)
_DATE_YMD_SLASH_RE = re.compile(r"(?<!\d)(\d{4})/(\d{1,2})/(\d{1,2})(?!\d)")
_DATE_YMD_DASH_RE = re.compile(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)")
_DATE_JP_KANJI_RE = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日")
_DATE_DMY_SLASH_RE = re.compile(r"(?<!\d)(\d{2})/(\d{2})/(\d{4})(?!\d)")

_SAFE_PLACEHOLDER_PHONES: frozenset[str] = frozenset(
    {
        "090-0000-0000",
        "09000000000",
        "03-0000-0000",
        "0570-000-000",
        "045-000-0000",
        "+81-3-0000-0000",
        "090-000-0000",
        "+84-90-000-0000",
        "(202) 555-0000",
        "+1-202-555-0000",
        "202-555-0000",
    }
)


class PiiLeakError(RuntimeError):
    """Raised when the Zero-PII Leak Assertion detects any surviving sensitive token or PII."""

    def __init__(self, findings: list[str]) -> None:
        self.findings = findings
        super().__init__("Zero-PII Leak Assertion FAILED: " + "; ".join(findings))


@dataclass(slots=True)
class AnonymizeConfig:
    """Configuration for deterministic format-preserving `.eml` pseudonymization."""

    seed: int = 42
    date_shift_days: int = -45
    jitter_pct: float = 0.17
    locale: LocaleCode = "ja"
    pseudonym_name: str | None = None
    pseudonym_email: str = "test.user@example.invalid"
    pseudonym_phone: str = "090-0000-0000"
    sensitive_terms: list[str] = field(default_factory=list)
    redact_terms: list[str] = field(default_factory=list)

    @property
    def resolved_pseudonym_name(self) -> str:
        if self.pseudonym_name:
            return self.pseudonym_name
        if self.locale == "vi":
            return "NGUYEN VAN TEST"
        return "TARO YAMADA"


@dataclass(slots=True)
class AnonymizedEmailResult:
    """Output of anonymizing a single `.eml` message."""

    anonymized_bytes: bytes
    sender: str
    sender_domain: str
    subject: str
    received_at: datetime | None
    body_text: str
    body_html: str | None
    content_type: str
    auto_collected_pii_count: int
    pii_assertion_passed: bool


def _passes_luhn(digits: str) -> bool:
    if not digits.isdigit() or not (13 <= len(digits) <= 19):
        return False
    total = 0
    for idx, ch in enumerate(digits[::-1]):
        val = int(ch)
        if idx % 2 == 1:
            val *= 2
            if val > 9:
                val -= 9
        total += val
    return total % 10 == 0


def decode_mime_header(value: str | None) -> str:
    """Decode RFC 2047 encoded email headers across ISO-2022-JP, cp932, and UTF-8."""
    if not value:
        return ""
    chunks: list[str] = []
    for data, charset in email.header.decode_header(value):
        if isinstance(data, bytes):
            decoded = _decode_bytes_with_fallbacks(data, charset)
            chunks.append(decoded)
        else:
            chunks.append(str(data))
    return "".join(chunks)


def _decode_bytes_with_fallbacks(payload: bytes, declared_charset: str | None) -> str:
    candidates: list[str] = []
    if declared_charset:
        norm = declared_charset.strip().lower().strip("\"'")
        if norm in ("shift-jis", "shift_jis", "sjis", "x-sjis"):
            candidates.append("cp932")
        candidates.append(norm)
    for enc in ("utf-8", "iso-2022-jp", "cp932", "euc-jp", "latin-1"):
        if enc not in candidates:
            candidates.append(enc)
    for enc in candidates:
        try:
            return payload.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return payload.decode("utf-8", errors="replace")


def _deterministic_unit_float(seed_key: str) -> float:
    """Map an arbitrary key to a deterministic float in [0.0, 1.0)."""
    digest = hashlib.sha256(seed_key.encode("utf-8")).digest()
    val = int.from_bytes(digest[:8], "big")
    return val / float(1 << 64)


def _deterministic_digits(seed_key: str, length: int) -> str:
    digest = hashlib.sha256(seed_key.encode("utf-8")).hexdigest()
    digits = "".join(str(int(ch, 16) % 10) for ch in digest)
    while len(digits) < length:
        digest = hashlib.sha256(digest.encode("utf-8")).hexdigest()
        digits += "".join(str(int(ch, 16) % 10) for ch in digest)
    return digits[:length]


def jitter_amount_string(
    raw_num: str,
    *,
    seed_key: str,
    jitter_pct: float = 0.17,
    currency_hint: str = "JPY",
) -> str:
    """Apply deterministic seeded +/-`jitter_pct` jitter while preserving exact punctuation."""
    num_s = raw_num.strip()
    if not num_s:
        return raw_num

    has_dot_thousands = bool(re.fullmatch(r"\d{1,3}(?:\.\d{3})+", num_s))
    has_comma_thousands = bool(re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d{2})?", num_s))
    has_decimals = bool(re.search(r"\.\d{2}$", num_s)) and not has_dot_thousands

    if has_dot_thousands:
        clean = num_s.replace(".", "")
    else:
        clean = num_s.replace(",", "")

    try:
        orig = Decimal(clean)
    except Exception:
        return raw_num
    if orig <= Decimal("0"):
        return raw_num

    # Choose a deterministic multiplier in [1 - jitter_pct, 1 - 0.04] U [1 + 0.04, 1 + jitter_pct]
    u = _deterministic_unit_float(seed_key)
    min_delta = min(0.04, jitter_pct * 0.5)
    span = max(0.001, jitter_pct - min_delta)
    if u < 0.5:
        mag = min_delta + (u * 2.0) * span
        factor = Decimal(str(round(1.0 - mag, 6)))
    else:
        mag = min_delta + ((u - 0.5) * 2.0) * span
        factor = Decimal(str(round(1.0 + mag, 6)))

    jittered = orig * factor

    if has_decimals:
        q = jittered.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if q <= Decimal("0"):
            q = Decimal("1.00")
        if q == orig:
            q = orig + Decimal("0.10")
        int_part, dec_part = f"{q:.2f}".split(".")
        if has_comma_thousands or int(int_part) >= 1000:
            return f"{int(int_part):,}.{dec_part}"
        return f"{int_part}.{dec_part}"

    # Zero-decimal currency / integer amount
    if currency_hint.upper() == "VND" and orig >= Decimal("10000"):
        rounded_int = int((jittered / Decimal("1000")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)) * 1000
    elif orig >= Decimal("100"):
        rounded_int = int((jittered / Decimal("10")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)) * 10
    else:
        rounded_int = int(jittered.quantize(Decimal("1"), rounding=ROUND_HALF_UP))

    orig_int = int(orig)
    if rounded_int <= 0:
        rounded_int = max(1, orig_int)
    if rounded_int == orig_int:
        step = 1000 if (currency_hint.upper() == "VND" and orig_int >= 10000) else (10 if orig_int >= 100 else 1)
        rounded_int = orig_int + step

    if has_dot_thousands:
        return f"{rounded_int:,}".replace(",", ".")
    if has_comma_thousands or rounded_int >= 1000:
        return f"{rounded_int:,}"
    return str(rounded_int)


def shift_dates_in_text(text: str, *, shift_days: int) -> str:
    """Shift all 4-digit-year dates uniformly by `shift_days`, preserving exact formatting."""
    if not text or shift_days == 0:
        return text

    delta = timedelta(days=shift_days)

    def _shift_ymd(year: int, month: int, day: int) -> tuple[int, int, int] | None:
        try:
            dt = datetime(year, month, day, tzinfo=UTC) + delta
            return dt.year, dt.month, dt.day
        except ValueError:
            return None

    def _repl_ymd_slash(m: re.Match[str]) -> str:
        y_s, mo_s, d_s = m.group(1), m.group(2), m.group(3)
        shifted = _shift_ymd(int(y_s), int(mo_s), int(d_s))
        if shifted is None:
            return m.group(0)
        ny, nm, nd = shifted
        mo_fmt = f"{nm:02d}" if len(mo_s) == 2 else str(nm)
        d_fmt = f"{nd:02d}" if len(d_s) == 2 else str(nd)
        return f"{ny:04d}/{mo_fmt}/{d_fmt}"

    def _repl_ymd_dash(m: re.Match[str]) -> str:
        y_s, mo_s, d_s = m.group(1), m.group(2), m.group(3)
        shifted = _shift_ymd(int(y_s), int(mo_s), int(d_s))
        if shifted is None:
            return m.group(0)
        ny, nm, nd = shifted
        mo_fmt = f"{nm:02d}" if len(mo_s) == 2 else str(nm)
        d_fmt = f"{nd:02d}" if len(d_s) == 2 else str(nd)
        return f"{ny:04d}-{mo_fmt}-{d_fmt}"

    def _repl_jp(m: re.Match[str]) -> str:
        y_s, mo_s, d_s = m.group(1), m.group(2), m.group(3)
        shifted = _shift_ymd(int(y_s), int(mo_s), int(d_s))
        if shifted is None:
            return m.group(0)
        ny, nm, nd = shifted
        mo_fmt = f"{nm:02d}" if len(mo_s) == 2 else str(nm)
        d_fmt = f"{nd:02d}" if len(d_s) == 2 else str(nd)
        return f"{ny:04d}年{mo_fmt}月{d_fmt}日"

    def _repl_dmy(m: re.Match[str]) -> str:
        d_s, mo_s, y_s = m.group(1), m.group(2), m.group(3)
        shifted = _shift_ymd(int(y_s), int(mo_s), int(d_s))
        if shifted is None:
            return m.group(0)
        ny, nm, nd = shifted
        return f"{nd:02d}/{nm:02d}/{ny:04d}"

    out = _DATE_YMD_SLASH_RE.sub(_repl_ymd_slash, text)
    out = _DATE_YMD_DASH_RE.sub(_repl_ymd_dash, out)
    out = _DATE_JP_KANJI_RE.sub(_repl_jp, out)
    out = _DATE_DMY_SLASH_RE.sub(_repl_dmy, out)
    return out


def _collect_auto_pii_terms(
    msg: email.message.Message,
    raw_texts: list[str],
    sender_email: str,
    *,
    pseudonym_name: str,
    pseudonym_email: str,
) -> list[str]:
    """Automatically harvest real recipient emails and greeted names for thorough redaction & check."""
    terms: list[str] = []
    pseudo_blob = f"{pseudonym_name} {pseudonym_email}".lower()
    pseudo_tokens = {
        tok
        for tok in re.split(r"[\s\u3000@._-]+", pseudo_blob)
        if tok
    }

    def _add(term: str) -> None:
        cleaned = term.strip()
        low = cleaned.lower()
        nfkc_low = unicodedata.normalize("NFKC", cleaned).lower()
        # Never add a token that is literally part of our target pseudonym placeholder
        if len(cleaned) < 3 or low in pseudo_tokens or nfkc_low in pseudo_tokens:
            return
        if low in pseudo_blob or nfkc_low in pseudo_blob:
            return
        if low not in {t.lower() for t in terms}:
            terms.append(cleaned)

    sender_lower = sender_email.strip().lower()
    for hdr_name in ("To", "Delivered-To", "Cc", "Bcc", "X-Original-To", "Return-Path"):
        for hdr_val in msg.get_all(hdr_name, []):
            decoded = decode_mime_header(hdr_val)
            display, addr = email.utils.parseaddr(decoded)
            if addr and addr.lower() != sender_lower and "example.invalid" not in addr.lower():
                _add(addr)
                local = addr.split("@", 1)[0]
                if len(local) >= 4 and local.lower() not in (
                    "noreply",
                    "no-reply",
                    "info",
                    "alerts",
                    "mail",
                    "user",
                ):
                    _add(local)
            if display and len(display.strip()) >= 3:
                _add(display.strip())

    # Collect greeted names from `<NAME>様` (normalize CRLF and collect both raw & NFKC forms)
    safe_greetings = {"お客", "お客様", "会員", "ご利用者", "taro yamada", "nguyen van test"}
    for txt in raw_texts:
        norm_txt = txt.replace("\r\n", "\n").replace("\r", "\n")
        for m in _JP_GREETING_LINE_RE.finditer(norm_txt):
            greeted_raw = m.group(2).strip()
            greeted_nfkc = unicodedata.normalize("NFKC", greeted_raw).strip()
            if greeted_nfkc and greeted_nfkc.lower() not in safe_greetings:
                _add(greeted_raw)
                _add(greeted_nfkc)
                for tok in re.split(r"[\s\u3000]+", greeted_raw):
                    tok_nfkc = unicodedata.normalize("NFKC", tok).strip()
                    if len(tok_nfkc) >= 3:
                        _add(tok)
                        _add(tok_nfkc)

    # Sort longest first so multi-word replacements run before sub-tokens
    terms.sort(key=len, reverse=True)
    return terms


def anonymize_text(
    text: str,
    *,
    config: AnonymizeConfig,
    file_key: str,
    auto_terms: list[str] | None = None,
    jitter_amounts: bool = True,
) -> str:
    """Apply format-preserving pseudonymization to a plain-text string or HTML text node."""
    if not text:
        return text

    # Normalize line endings internally so `^...$` multiline anchors never break on CRLF
    had_crlf = "\r\n" in text
    out = text.replace("\r\n", "\n").replace("\r", "\n")
    pseudo_name = config.resolved_pseudonym_name
    pseudo_email = config.pseudonym_email
    amount_counter = 0

    # 1. Greetings (`<NAME>様`, `Dear <NAME>`, `Kính gửi <NAME>`)
    def _repl_jp_greet(m: re.Match[str]) -> str:
        inner = unicodedata.normalize("NFKC", m.group(2)).strip()
        if inner in ("お客", "会員", "ご利用者"):
            return m.group(0)
        return f"{m.group(1)}{pseudo_name}{m.group(3)}{m.group(4)}"

    out = _JP_GREETING_LINE_RE.sub(_repl_jp_greet, out)
    out = _EN_GREETING_LINE_RE.sub(
        lambda m: f"{m.group(1)}{m.group(2)}{m.group(3)}{pseudo_name}{m.group(5)}{m.group(6)}",
        out,
    )
    out = _VI_GREETING_LINE_RE.sub(
        lambda m: f"{m.group(1)}{m.group(2)}{m.group(3)}{pseudo_name}{m.group(5)}",
        out,
    )

    # 2. Explicitly labeled personal names
    out = _LABELED_NAME_RE.sub(lambda m: f"{m.group('label')}{pseudo_name}", out)

    # 3. Auto-harvested recipient tokens & optional --redact-terms
    for term in [*(auto_terms or []), *config.redact_terms]:
        if not term or len(term) < 2:
            continue
        replacement = pseudo_email if "@" in term else pseudo_name
        out = re.sub(re.escape(term), replacement, out, flags=re.IGNORECASE)

    # 4. Masked & full credit/debit card numbers (format-preserving -> ****9999)
    def _repl_masked_card(m: re.Match[str]) -> str:
        if m.group("mask"):
            prefix = "4000-" if m.group("prefix") else ""
            return f"{prefix}{m.group('mask')}9999"
        return f"{m.group('short_mask')}9999"

    out = _MASKED_CARD_RE.sub(_repl_masked_card, out)

    def _repl_full_card(m: re.Match[str]) -> str:
        raw = m.group(0)
        digits = re.sub(r"\D", "", raw)
        if _passes_luhn(digits):
            if "-" in raw:
                return "4000-0000-0000-9999"
            if " " in raw:
                return "4000 0000 0000 9999"
            return "****9999"
        return raw

    out = _FULL_CARD_RE.sub(_repl_full_card, out)

    # 5. Labeled bank account numbers (exact length preserved -> 0000123456)
    def _repl_bank_acct(m: re.Match[str]) -> str:
        raw_acct = m.group("acct").strip()
        digit_len = sum(1 for c in raw_acct if c.isdigit())
        base = "0000123456"
        if digit_len <= len(base):
            synthetic = base[-digit_len:] if digit_len > 0 else base
        else:
            synthetic = ("0" * (digit_len - 6)) + "123456"
        return f"{m.group('label')}{synthetic}"

    out = _BANK_ACCOUNT_RE.sub(_repl_bank_acct, out)

    # 6. Branch names & reference / receipt IDs (format-preserving)
    out = _BRANCH_NAME_RE.sub(
        lambda m: f"{m.group('label')}{'テスト支店' if config.locale == 'ja' else 'Test Branch'}",
        out,
    )

    ref_idx = 0

    def _repl_ref_id(m: re.Match[str]) -> str:
        nonlocal ref_idx
        ref_idx += 1
        raw_val = m.group("val")
        # Preserve exact character class shape (digits -> deterministic digits, letters -> X)
        syn_digits = _deterministic_digits(f"{config.seed}:{file_key}:ref:{ref_idx}", len(raw_val))
        rebuilt: list[str] = []
        d_pos = 0
        for ch in raw_val:
            if ch.isdigit():
                rebuilt.append(syn_digits[d_pos])
                d_pos += 1
            elif ch.isalpha():
                rebuilt.append("A" if ch.isupper() else "a")
            else:
                rebuilt.append(ch)
        return f"{m.group('label')}{''.join(rebuilt)}"

    out = _REF_ID_RE.sub(_repl_ref_id, out)

    # 7. OTP / authentication codes -> format-matched zeroes (`000000`)
    out = _OTP_CODE_RE.sub(lambda m: f"{m.group('label')}{'0' * len(m.group('code'))}", out)

    # 8. Government IDs
    out = _GOV_ID_RE.sub(lambda m: f"{m.group('label')}{'0' * len(re.sub(r'[^0-9]', '', m.group('val')))}", out)

    # 9. Emails in body -> test.user@example.invalid
    out = _EMAIL_RE.sub(pseudo_email, out)

    # 10. Addresses (labeled + unlabeled JP/VN)
    synth_addr = (
        "〒100-0001 東京都千代田区テスト1-2-3"
        if config.locale == "ja"
        else "123 Duong Test, P. Ben Nghe, Q. 1, TP. HCM"
    )
    out = _LABELED_ADDRESS_RE.sub(lambda m: f"{m.group('label')}{synth_addr}", out)
    out = _JP_ADDRESS_RE.sub(synth_addr, out)
    out = _JP_POSTAL_ONLY_RE.sub("〒100-0001", out)
    out = _VN_ADDRESS_RE.sub("123 Duong Test, P. Ben Nghe, Q. 1, TP. HCM", out)

    # 11. Phone numbers (format-preserving synthetic placeholders)
    for phone_re, phone_repl in _PHONE_REPLACEMENTS:
        out = phone_re.sub(phone_repl, out)

    # 12. Deterministic seeded amount jitter (+/-17%)
    if jitter_amounts and config.jitter_pct > 0:
        def _repl_labeled_jpy(m: re.Match[str]) -> str:
            nonlocal amount_counter
            amount_counter += 1
            new_num = jitter_amount_string(
                m.group("num"),
                seed_key=f"{config.seed}:{file_key}:amt:{amount_counter}",
                jitter_pct=config.jitter_pct,
                currency_hint="JPY",
            )
            return f"{m.group('prefix')}{new_num}"

        def _repl_prefixed_amt(m: re.Match[str]) -> str:
            nonlocal amount_counter
            amount_counter += 1
            pref = m.group("prefix")
            ccy = "VND" if ("₫" in pref or "VND" in pref.upper()) else (
                "USD" if ("$" in pref or "USD" in pref.upper()) else "JPY"
            )
            new_num = jitter_amount_string(
                m.group("num"),
                seed_key=f"{config.seed}:{file_key}:amt:{amount_counter}",
                jitter_pct=config.jitter_pct,
                currency_hint=ccy,
            )
            return f"{pref}{m.group('sign')}{new_num}"

        def _repl_suffixed_amt(m: re.Match[str]) -> str:
            nonlocal amount_counter
            amount_counter += 1
            suff = m.group("suffix")
            ccy = "VND" if ("vnd" in suff.lower() or "đ" in suff.lower() or "₫" in suff) else (
                "USD" if "usd" in suff.lower() else "JPY"
            )
            new_num = jitter_amount_string(
                m.group("num"),
                seed_key=f"{config.seed}:{file_key}:amt:{amount_counter}",
                jitter_pct=config.jitter_pct,
                currency_hint=ccy,
            )
            return f"{m.group('sign')}{new_num}{suff}"

        out = _LABELED_JPY_AMOUNT_RE.sub(_repl_labeled_jpy, out)
        out = _CURRENCY_PREFIX_AMOUNT_RE.sub(_repl_prefixed_amt, out)
        out = _CURRENCY_SUFFIX_AMOUNT_RE.sub(_repl_suffixed_amt, out)

    # 13. Uniform date shift (-45 days default)
    out = shift_dates_in_text(out, shift_days=config.date_shift_days)
    if had_crlf:
        out = out.replace("\n", "\r\n")
    return out


def anonymize_html(
    raw_html: str,
    *,
    config: AnonymizeConfig,
    file_key: str,
    auto_terms: list[str] | None = None,
) -> str:
    """Anonymize HTML text/tail nodes while preserving 100% of DOM tags, classes, IDs, and tables."""
    if not raw_html or not raw_html.strip():
        return raw_html
    if lxml_html is None:  # pragma: no cover
        return anonymize_text(raw_html, config=config, file_key=file_key, auto_terms=auto_terms)

    parser = lxml_html.HTMLParser(remove_comments=True, remove_pis=True)
    try:
        doc = lxml_html.fromstring(raw_html, parser=parser)
    except Exception:
        return anonymize_text(raw_html, config=config, file_key=file_key, auto_terms=auto_terms)

    node_idx = 0
    for el in doc.iter():
        if el.text and el.text.strip():
            node_idx += 1
            el.text = anonymize_text(
                el.text,
                config=config,
                file_key=f"{file_key}:html_t:{node_idx}",
                auto_terms=auto_terms,
            )
        if el.tail and el.tail.strip():
            node_idx += 1
            el.tail = anonymize_text(
                el.tail,
                config=config,
                file_key=f"{file_key}:html_tail:{node_idx}",
                auto_terms=auto_terms,
            )
        href = el.attrib.get("href")
        if href:
            lower_href = href.strip().lower()
            if lower_href.startswith("mailto:"):
                el.attrib["href"] = f"mailto:{config.pseudonym_email}"
            elif lower_href.startswith("tel:"):
                el.attrib["href"] = f"tel:{config.pseudonym_phone}"

    return str(lxml_html.tostring(doc, encoding="unicode", method="html"))


def assert_zero_pii_leak(
    raw_eml_bytes: bytes,
    *,
    sensitive_terms: list[str],
    allowed_from_emails: set[str] | None = None,
    pseudonym_email: str = "test.user@example.invalid",
) -> None:
    """Strict Zero-PII Leak Assertion over headers, decoded MIME parts, and raw serialized bytes."""
    findings: list[str] = []
    msg = email.message_from_bytes(raw_eml_bytes)
    allowed_emails = {e.lower() for e in (allowed_from_emails or set())}
    allowed_emails.add(pseudonym_email.lower())

    # 1. Verify no personal transport headers survived
    for hdr_key in msg.keys():
        if hdr_key.lower() in _STRIPPED_TRANSPORT_HEADERS:
            findings.append(f"stripped_header_present:{hdr_key}")

    # Collect searchable surfaces: decoded headers + decoded body parts + raw serialized text
    decoded_headers: list[str] = []
    for key, val in msg.items():
        decoded_headers.append(f"{key}: {decode_mime_header(val)}")
    headers_blob = "\n".join(decoded_headers)

    body_blobs: list[str] = []
    parts = list(msg.walk()) if msg.is_multipart() else [msg]
    for part in parts:
        if part.is_multipart():
            continue
        ct = part.get_content_type().lower()
        if ct in _SIGNATURE_MIME_TYPES:
            findings.append(f"signature_part_present:{ct}")
            continue
        if ct.startswith("text/"):
            raw_payload = part.get_payload(decode=True)
            payload_bytes = raw_payload if isinstance(raw_payload, bytes) else b""
            body_blobs.append(_decode_bytes_with_fallbacks(payload_bytes, part.get_content_charset()))

    raw_blob = raw_eml_bytes.decode("utf-8", errors="ignore")
    full_surface = "\n".join([headers_blob, *body_blobs, raw_blob])
    full_lower = full_surface.lower()
    full_nfkc_lower = unicodedata.normalize("NFKC", full_surface).lower()

    # 2. Assert ZERO sensitive terms survived anywhere (raw OR Unicode NFKC normalized)
    for term in sensitive_terms:
        cleaned = term.strip()
        if not cleaned:
            continue
        cleaned_nfkc = unicodedata.normalize("NFKC", cleaned).lower()
        if cleaned.lower() in full_lower or cleaned_nfkc in full_nfkc_lower:
            # Never echo the actual sensitive secret in the error message
            term_hash = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:8]
            findings.append(f"sensitive_term_leaked(sha256={term_hash},len={len(cleaned)})")

    # 2b. Assert ZERO unmasked Japanese greeting names or non-zero OTP codes survive
    allowed_greet_nfkc = {
        "taro yamada",
        "nguyen van test",
        "お客",
        "お客様",
        "会員",
        "ご利用者",
    }
    for body_part in body_blobs:
        norm_body = body_part.replace("\r\n", "\n").replace("\r", "\n")
        for gm in _JP_GREETING_LINE_RE.finditer(norm_body):
            greet_nfkc = unicodedata.normalize("NFKC", gm.group(2)).strip().lower()
            if greet_nfkc and greet_nfkc not in allowed_greet_nfkc:
                findings.append("unmasked_jp_greeting_name")
        for om in _OTP_CODE_RE.finditer(norm_body):
            if set(om.group("code")) != {"0"}:
                findings.append("unmasked_otp_code")

    # 3. Assert ZERO unapproved email addresses survived
    for body_part in body_blobs:
        for found_email in _EMAIL_RE.findall(body_part):
            low = found_email.lower()
            if low not in allowed_emails and not low.endswith(".example.invalid"):
                findings.append(f"personal_email_leaked_in_body(domain={low.split('@')[-1]})")

    for hdr_name in ("To", "Cc", "Bcc", "Reply-To"):
        for hdr_val in msg.get_all(hdr_name, []):
            _, addr = email.utils.parseaddr(decode_mime_header(hdr_val))
            if addr and addr.lower() not in allowed_emails and not addr.lower().endswith(".example.invalid"):
                findings.append(f"personal_email_leaked_in_header:{hdr_name}")

    # 4. Assert ZERO Luhn-valid real card numbers survived
    for m in _FULL_CARD_RE.finditer("\n".join(body_blobs)):
        digits = re.sub(r"\D", "", m.group(0))
        if _passes_luhn(digits) and digits != "4000000000009999":
            findings.append("luhn_card_number_leaked")

    # 5. Assert ZERO real phone numbers (outside safe synthetic 0000 placeholders) survived
    for body_part in body_blobs:
        for phone_re, _ in _PHONE_REPLACEMENTS:
            for m in phone_re.finditer(body_part):
                if m.group(0).strip() not in _SAFE_PLACEHOLDER_PHONES:
                    findings.append("phone_number_leaked")

    if findings:
        raise PiiLeakError(sorted(set(findings)))


def anonymize_eml_bytes(
    raw_bytes: bytes,
    *,
    config: AnonymizeConfig,
    file_key: str = "eml",
) -> AnonymizedEmailResult:
    """Decode, format-preserving anonymize, rebuild MIME, and Zero-PII verify an `.eml`."""
    orig_msg = email.message_from_bytes(raw_bytes)

    raw_from = decode_mime_header(orig_msg.get("From", ""))
    from_display, from_addr = email.utils.parseaddr(raw_from)
    from_addr = (from_addr or "noreply@bank.example.invalid").strip()
    sender_domain = from_addr.rsplit("@", 1)[-1].lower() if "@" in from_addr else "unknown.local"

    raw_subject = decode_mime_header(orig_msg.get("Subject", ""))

    # Shift Date header uniformly
    shifted_dt: datetime | None = None
    raw_date = orig_msg.get("Date")
    if raw_date:
        try:
            parsed_dt = email.utils.parsedate_to_datetime(raw_date)
            if parsed_dt.tzinfo is None:
                parsed_dt = parsed_dt.replace(tzinfo=UTC)
            shifted_dt = parsed_dt + timedelta(days=config.date_shift_days)
        except Exception:
            shifted_dt = None

    # Extract all text/plain and text/html parts first so auto-PII harvesting sees everything
    text_parts: list[tuple[str, str]] = []  # (subtype, decoded_text)
    walk_parts = list(orig_msg.walk()) if orig_msg.is_multipart() else [orig_msg]
    for part in walk_parts:
        if part.is_multipart():
            continue
        ct = part.get_content_type().lower()
        if ct in _SIGNATURE_MIME_TYPES:
            continue
        if ct in ("text/plain", "text/html"):
            raw_payload = part.get_payload(decode=True)
            payload_bytes = raw_payload if isinstance(raw_payload, bytes) else b""
            decoded = _decode_bytes_with_fallbacks(payload_bytes, part.get_content_charset())
            text_parts.append((ct.split("/", 1)[1], decoded))

    auto_terms = _collect_auto_pii_terms(
        orig_msg,
        [raw_subject, *(t for _, t in text_parts)],
        sender_email=from_addr,
        pseudonym_name=config.resolved_pseudonym_name,
        pseudonym_email=config.pseudonym_email,
    )

    anon_subject = anonymize_text(
        raw_subject,
        config=config,
        file_key=f"{file_key}:subj",
        auto_terms=auto_terms,
        jitter_amounts=True,
    )

    anon_plain_parts: list[str] = []
    anon_html_parts: list[str] = []
    rebuilt_mime_parts: list[MIMEText] = []

    for idx, (subtype, decoded_body) in enumerate(text_parts):
        if subtype == "html":
            anon_body = anonymize_html(
                decoded_body,
                config=config,
                file_key=f"{file_key}:part{idx}",
                auto_terms=auto_terms,
            )
            anon_html_parts.append(anon_body)
            rebuilt_mime_parts.append(MIMEText(anon_body, _subtype="html", _charset="utf-8"))
        else:
            anon_body = anonymize_text(
                decoded_body,
                config=config,
                file_key=f"{file_key}:part{idx}",
                auto_terms=auto_terms,
                jitter_amounts=True,
            )
            anon_plain_parts.append(anon_body)
            rebuilt_mime_parts.append(MIMEText(anon_body, _subtype="plain", _charset="utf-8"))

    # Rebuild clean RFC 5322 MIME structure (preserving single-part vs multipart/alternative)
    out_msg: email.message.Message
    if len(rebuilt_mime_parts) == 1:
        out_msg = rebuilt_mime_parts[0]
        content_type = f"text/{text_parts[0][0]}"
    elif len(rebuilt_mime_parts) > 1:
        sub = "alternative" if (anon_plain_parts and anon_html_parts) else "mixed"
        mp = MIMEMultipart(sub)
        for p in rebuilt_mime_parts:
            mp.attach(p)
        out_msg = mp
        content_type = f"multipart/{sub}"
    else:
        out_msg = MIMEText("", _subtype="plain", _charset="utf-8")
        content_type = "text/plain"

    # Set clean anonymized headers ONLY (never carrying Received / Delivered-To / DKIM / real To)
    clean_from = (
        f"{email.header.Header(from_display, 'utf-8').encode()} <{from_addr}>"
        if from_display and from_display.lower() != from_addr.lower()
        else from_addr
    )
    out_msg["From"] = clean_from
    out_msg["To"] = config.pseudonym_email
    out_msg["Subject"] = email.header.Header(anon_subject, "utf-8").encode()
    if shifted_dt is not None:
        out_msg["Date"] = email.utils.format_datetime(shifted_dt)
    msg_hash = hashlib.sha256(f"{config.seed}:{file_key}:{anon_subject}".encode()).hexdigest()[:16]
    out_msg["Message-ID"] = f"<anon-{msg_hash}@{sender_domain}>"

    anonymized_bytes = out_msg.as_bytes()

    # Run MANDATORY Zero-PII Leak Assertion against BOTH auto-harvested PII & user sensitive_terms
    combined_assert_terms = list(config.sensitive_terms)
    for t in auto_terms:
        if t.lower() not in {x.lower() for x in combined_assert_terms}:
            combined_assert_terms.append(t)

    assert_zero_pii_leak(
        anonymized_bytes,
        sensitive_terms=combined_assert_terms,
        allowed_from_emails={from_addr},
        pseudonym_email=config.pseudonym_email,
    )

    return AnonymizedEmailResult(
        anonymized_bytes=anonymized_bytes,
        sender=from_addr,
        sender_domain=sender_domain,
        subject=anon_subject,
        received_at=shifted_dt,
        body_text="\n".join(anon_plain_parts),
        body_html="\n".join(anon_html_parts) if anon_html_parts else None,
        content_type=content_type,
        auto_collected_pii_count=len(auto_terms),
        pii_assertion_passed=True,
    )


def _infer_expected_action_and_items(res: AnonymizedEmailResult) -> tuple[str, list[dict[str, Any]]]:
    """Build deterministic scaffold ground truth from an anonymized email."""
    subj = res.subject
    body = res.body_text
    if not body and res.body_html and lxml_html is not None:
        try:
            doc = lxml_html.fromstring(res.body_html)
            body = str(doc.text_content()) if isinstance(doc, lxml_html.HtmlElement) else res.body_html
        except Exception:
            body = res.body_html

    # 1. Forwarding verification?
    if (
        "forwarding-noreply@google.com" in res.sender.lower()
        or "forwarding confirmation" in subj.lower()
        or "転送の確認" in subj
    ):
        return "gmail_verify", []

    # 2. OTP / 2FA / security alert?
    if re.search(
        r"(?:認証コード|ワンタイムパスワード|確認コード|verification\s+code|\botp\b|mã\s+xác\s+thực)",
        subj,
        re.IGNORECASE,
    ):
        return "dropped_otp", []

    # 3. Extract monetary amount (labeled JPY, symbol JPY/VND/USD)
    amount_val: Decimal | None = None
    currency_val: str | None = None
    m_lbl = _LABELED_JPY_AMOUNT_RE.search(body)
    if m_lbl:
        amount_val = Decimal(m_lbl.group("num").replace(",", ""))
        currency_val = "JPY"
    else:
        m_pre = _CURRENCY_PREFIX_AMOUNT_RE.search(body)
        if m_pre:
            pref = m_pre.group("prefix")
            currency_val = (
                "VND"
                if ("₫" in pref or "VND" in pref.upper())
                else ("USD" if ("$" in pref or "USD" in pref.upper()) else "JPY")
            )
            num_raw = m_pre.group("num")
            clean = num_raw.replace(".", "") if currency_val == "VND" else num_raw.replace(",", "")
            amount_val = Decimal(clean)
        else:
            m_suf = _CURRENCY_SUFFIX_AMOUNT_RE.search(body)
            if m_suf:
                suff = m_suf.group("suffix")
                currency_val = (
                    "VND"
                    if ("vnd" in suff.lower() or "đ" in suff.lower() or "₫" in suff)
                    else ("USD" if "usd" in suff.lower() else "JPY")
                )
                num_raw = m_suf.group("num")
                clean = num_raw.replace(".", "") if currency_val == "VND" else num_raw.replace(",", "")
                amount_val = Decimal(clean)

    if amount_val is None or currency_val is None:
        return "no_transactions", []

    # Extract merchant
    merchant_m = re.search(
        r"(?:ご利用先|利用店名|加盟店(?:名)?|店舗名|振込先|merchant|store|nội\s+dung)"
        r"[\s\u3000]*[:：][\s\u3000]*([^\r\n]{2,120})",
        body,
        re.IGNORECASE,
    )
    merchant = merchant_m.group(1).strip() if merchant_m else "UNKNOWN_MERCHANT"

    # Extract date (from body first, else shifted email Date header)
    occurred_date: str | None = None
    for pat, kind in (
        (_DATE_YMD_SLASH_RE, "ymd"),
        (_DATE_YMD_DASH_RE, "ymd"),
        (_DATE_JP_KANJI_RE, "ymd"),
        (_DATE_DMY_SLASH_RE, "dmy"),
    ):
        dm = pat.search(body)
        if dm:
            if kind == "ymd":
                occurred_date = f"{int(dm.group(1)):04d}-{int(dm.group(2)):02d}-{int(dm.group(3)):02d}"
            else:
                occurred_date = f"{int(dm.group(3)):04d}-{int(dm.group(2)):02d}-{int(dm.group(1)):02d}"
            break
    if occurred_date is None and res.received_at is not None:
        # Preserve local calendar date from the email's Date header timezone (e.g. JST +09:00)
        occurred_date = res.received_at.date().isoformat()

    tx_type = "expense"
    if re.search(r"(?:返金|refund|hoàn\s+tiền)", subj + " " + body, re.IGNORECASE):
        tx_type = "refund"
    elif re.search(r"(?:ご入金|入金のお知らせ|salary|tiền\s+vào|credited)", subj, re.IGNORECASE):
        tx_type = "income"

    return "ingested", [
        {
            "tx_type": tx_type,
            "amount": str(amount_val),
            "currency": currency_val,
            "merchant": merchant,
            "occurred_date": occurred_date,
        }
    ]


def build_ground_truth_scaffold(
    res: AnonymizedEmailResult,
    *,
    fixture_id: str,
    eml_filename: str,
    split: Literal["public_ci", "private_holdout"] = "public_ci",
) -> dict[str, Any]:
    """Generate a deterministic ground-truth JSON fixture paired with an anonymized `.eml`."""
    expected_action, expected_txs = _infer_expected_action_and_items(res)
    return {
        "fixture_id": fixture_id,
        "split": split,
        "eml_file": eml_filename,
        "sender": res.sender,
        "sender_domain": res.sender_domain,
        "subject": res.subject,
        "received_at": res.received_at.isoformat() if res.received_at else None,
        "content_type": res.content_type,
        "has_html": res.body_html is not None,
        "expected_action": expected_action,
        "expected_transactions": expected_txs,
        "pii_assertion_passed": res.pii_assertion_passed,
    }


def _classify_semantic_slug(res: AnonymizedEmailResult) -> str:
    action, _ = _infer_expected_action_and_items(res)
    if action == "dropped_otp":
        return "otp"
    if action == "gmail_verify":
        return "forward_verify"
    if "振込" in res.subject or "transfer" in res.subject.lower():
        return "transfer"
    if "デビット" in res.subject or "debit" in res.sender_domain:
        return "visa_debit"
    return "alert"


def _load_sensitive_terms(cli_terms: list[str], terms_file: Path | None) -> list[str]:
    terms: list[str] = []
    for raw in cli_terms:
        for tok in raw.split(","):
            if tok.strip():
                terms.append(tok.strip())
    if terms_file is not None and terms_file.exists():
        for line in terms_file.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                terms.append(stripped)
    return terms


def process_path(
    *,
    input_path: Path,
    output_dir: Path,
    config: AnonymizeConfig,
    holdout_dir: Path | None = None,
    holdout_indices: set[int] | None = None,
    write_ground_truth: bool = True,
    filename_prefix: str = "anon",
) -> list[dict[str, Any]]:
    """Anonymize a single `.eml` file or all `.eml` files in a directory with optional holdout split."""
    if input_path.is_file():
        eml_files = [input_path]
    elif input_path.is_dir():
        eml_files = sorted(
            p for p in input_path.iterdir() if p.is_file() and p.suffix.lower() == ".eml"
        )
    else:
        raise FileNotFoundError(f"Input path does not exist: {input_path}")

    if not eml_files:
        raise FileNotFoundError(f"No .eml files found under: {input_path}")

    output_dir.mkdir(parents=True, exist_ok=True)
    if holdout_dir is not None:
        holdout_dir.mkdir(parents=True, exist_ok=True)

    holdout_set = holdout_indices or set()
    slug_counts: dict[tuple[str, str], int] = {}
    manifest: list[dict[str, Any]] = []

    for idx, src_path in enumerate(eml_files, start=1):
        raw_bytes = src_path.read_bytes()
        res = anonymize_eml_bytes(
            raw_bytes,
            config=config,
            file_key=f"{filename_prefix}:{idx}",
        )
        is_holdout = idx in holdout_set and holdout_dir is not None
        target_dir = holdout_dir if (is_holdout and holdout_dir is not None) else output_dir
        split_label: Literal["public_ci", "private_holdout"] = (
            "private_holdout" if is_holdout else "public_ci"
        )

        semantic = _classify_semantic_slug(res)
        key = (split_label, semantic)
        slug_counts[key] = slug_counts.get(key, 0) + 1
        seq = slug_counts[key]
        suffix_tag = "holdout_" if is_holdout else ""
        stem = f"{filename_prefix}_{semantic}_{suffix_tag}{seq:02d}"
        eml_filename = f"{stem}.eml"
        out_eml_path = target_dir / eml_filename
        out_eml_path.write_bytes(res.anonymized_bytes)

        gt_payload = build_ground_truth_scaffold(
            res,
            fixture_id=stem,
            eml_filename=eml_filename,
            split=split_label,
        )
        if write_ground_truth:
            gt_path = target_dir / f"{stem}.json"
            gt_path.write_text(
                json.dumps(gt_payload, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

        manifest.append(
            {
                "index": idx,
                "fixture_id": stem,
                "split": split_label,
                "output_eml": str(out_eml_path),
                "expected_action": gt_payload["expected_action"],
                "expected_tx_count": len(gt_payload["expected_transactions"]),
                "pii_assertion_passed": res.pii_assertion_passed,
            }
        )

    return manifest


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Format-preserving PII anonymizer for real bank .eml fixtures."
    )
    parser.add_argument("--input", required=True, type=Path, help="Input .eml file or directory")
    parser.add_argument(
        "--output-dir",
        required=True,
        type=Path,
        help="Output directory for public CI-safe anonymized .eml fixtures",
    )
    parser.add_argument(
        "--holdout-dir",
        type=Path,
        default=None,
        help="Optional gitignored directory for private holdout fixtures",
    )
    parser.add_argument(
        "--holdout-indices",
        type=str,
        default="",
        help="Comma-separated 1-based file indices to route to --holdout-dir (e.g. '5')",
    )
    parser.add_argument("--seed", type=int, default=42, help="Deterministic RNG seed")
    parser.add_argument(
        "--date-shift-days",
        type=int,
        default=-45,
        help="Uniform date shift in days (default: -45)",
    )
    parser.add_argument(
        "--jitter-pct",
        type=float,
        default=0.17,
        help="Deterministic amount jitter bound (default: 0.17 for +/-17%%)",
    )
    parser.add_argument("--locale", choices=("ja", "vi", "en"), default="ja")
    parser.add_argument("--pseudonym-name", type=str, default=None)
    parser.add_argument("--filename-prefix", type=str, default="anon")
    parser.add_argument(
        "--sensitive-terms",
        action="append",
        default=[],
        help="Comma-separated sensitive tokens that MUST NOT survive in output (aborts non-zero)",
    )
    parser.add_argument(
        "--sensitive-terms-file",
        type=Path,
        default=None,
        help="File listing sensitive terms (one per line) checked by Zero-PII Leak Assertion",
    )
    parser.add_argument(
        "--redact-terms",
        action="append",
        default=[],
        help="Optional extra literal terms to replace with pseudonym before leak check",
    )
    parser.add_argument(
        "--write-ground-truth",
        action="store_true",
        help="Write scaffolded ground-truth JSON alongside each anonymized .eml",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    sensitive_terms = _load_sensitive_terms(args.sensitive_terms, args.sensitive_terms_file)
    redact_terms = _load_sensitive_terms(args.redact_terms, None)
    holdout_indices: set[int] = set()
    if args.holdout_indices.strip():
        for tok in args.holdout_indices.split(","):
            if tok.strip():
                holdout_indices.add(int(tok.strip()))

    config = AnonymizeConfig(
        seed=args.seed,
        date_shift_days=args.date_shift_days,
        jitter_pct=args.jitter_pct,
        locale=args.locale,
        pseudonym_name=args.pseudonym_name,
        sensitive_terms=sensitive_terms,
        redact_terms=redact_terms,
    )

    try:
        manifest = process_path(
            input_path=args.input,
            output_dir=args.output_dir,
            config=config,
            holdout_dir=args.holdout_dir,
            holdout_indices=holdout_indices,
            write_ground_truth=args.write_ground_truth,
            filename_prefix=args.filename_prefix,
        )
    except PiiLeakError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    print(json.dumps({"processed": len(manifest), "fixtures": manifest}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
