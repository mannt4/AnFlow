"""Deterministic Local PII Scrubber (VN / JP / US).

Masks sensitive personal identifiers strictly BEFORE any external LLM call or trace log:
- Payment card numbers -> `[CARD_XXXX]` (retaining ONLY last 4 digits for account matching)
- Full bank account numbers -> `[BANK_ACCOUNT]`
- Phone numbers (VN / JP / US) -> `[PHONE]`
- Delivery / postal / billing addresses (VN / JP / US) -> `[ADDRESS]`
- Personal email addresses -> `[EMAIL]`
- Government IDs (CCCD / MyNumber / SSN) -> `[GOV_ID]`

Also provides DOM-preserving HTML scrubbing (`scrub_html_pii`) so CSS/XPath selectors
and DOM structure fingerprints remain intact after PII redaction.
"""

from __future__ import annotations

import re

from lxml import html as lxml_html

from app.privacy.models import PiiScrubResult


def _passes_luhn(digits: str) -> bool:
    if not digits.isdigit() or not (13 <= len(digits) <= 19):
        return False
    total = 0
    reverse_digits = digits[::-1]
    for idx, ch in enumerate(reverse_digits):
        val = int(ch)
        if idx % 2 == 1:
            val *= 2
            if val > 9:
                val -= 9
        total += val
    return total % 10 == 0


# --- Card Numbers (retain last 4 as [CARD_XXXX]) ---
# Masked cards: ****-****-****-9012, 4532 **** **** 9012, XXXX XXXX XXXX 9012, •••• 9012
_MASKED_CARD_RE = re.compile(
    r"(?<!\d)(?:"
    r"(?:\d{4}[\s-])?(?:[*Xx•●]{4}[\s-]?){2,3}(\d{4})"
    r"|(?:[*Xx•●]{4,12}[\s-]?)(\d{4})"
    r")(?!\d)"
)

# Full unmasked card numbers (13-19 digits with optional space/hyphen separators)
_FULL_CARD_RE = re.compile(
    r"(?<!\d)(?:4\d{3}|5[1-5]\d{2}|222[1-9]|22[3-9]\d|2[3-6]\d{2}|27[01]\d|2720|"
    r"3[47]\d{2}|35(?:2[89]|[3-8]\d)|6(?:011|5\d{2}))"
    r"(?:[\s-]?\d{4}){2,3}(?:[\s-]?\d{1,3})?(?!\d)"
)

# --- Bank Account Numbers (labeled across VN / JP / EN) ---
_BANK_ACCOUNT_LABELED_RE = re.compile(
    r"(?P<label>"
    r"(?:số\s+tài\s+khoản|tài\s+khoản(?:\s+(?:nguồn|đích|nhận|thanh\s+toán))?|"
    r"số\s+tk|stk|tk\s*(?:nguồn|nhận|số)?|"
    r"account\s*(?:number|no\.?|#)|acct\.?\s*(?:no\.?|#)?|iban|"
    r"口座番号|(?:普通|当座)(?:口座)?\s*(?:番号)?)"
    r"\s*[:：#]?\s*)"
    r"(?P<acct>(?:[A-Z]{2}\d{2}[A-Z0-9]{10,30}|\d[\d\s-]{5,18}\d))",
    re.IGNORECASE,
)

# --- Government IDs (labeled) ---
_GOV_ID_RE = re.compile(
    r"(?P<label>(?:cccd|cmnd|căn\s+cước|マイナンバー|個人番号|ssn|social\s+security)"
    r"\s*[:：#]?\s*)"
    r"(?P<val>\d{3}[-\s]?\d{2}[-\s]?\d{4}|\d{9,12})",
    re.IGNORECASE,
)

# --- Personal Emails ---
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")

# --- Phone Numbers (VN / JP / US) ---
_PHONE_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Vietnam: +84 / 84 / 0 followed by mobile/landline prefixes
    re.compile(r"(?<!\d)(?:\+84|84)[\s.-]?(?:[235789]\d{1,2})[\s.-]?\d{3}[\s.-]?\d{3,4}(?!\d)"),
    re.compile(r"(?<!\d)0(?:3[2-9]|5[2689]|7[06-9]|8[1-9]|9\d)[\s.-]?\d{3}[\s.-]?\d{4}(?!\d)"),
    # Japan: +81 or domestic mobile (090/080/070/050) / toll-free (0120) / major area codes (03/06)
    re.compile(r"(?<!\d)\+81[\s.-]?(?:[789]0|[1-9]\d?)[\s.-]?\d{3,4}[\s.-]?\d{4}(?!\d)"),
    re.compile(r"(?<!\d)0(?:[789]0|50)[\s-]\d{4}[\s-]\d{4}(?!\d)"),
    re.compile(r"(?<!\d)0(?:[789]0|50)\d{8}(?!\d)"),
    re.compile(r"(?<!\d)(?:0120[\s-]\d{3}[\s-]\d{3}|0(?:3|6)[\s-]\d{4}[\s-]\d{4})(?!\d)"),
    # US: +1 (xxx) xxx-xxxx, (xxx) xxx-xxxx, xxx-xxx-xxxx (carefully avoiding YYYY-MM-DD)
    re.compile(r"(?<!\d)(?:\+1[\s.-]?)?\([2-9]\d{2}\)[\s.-]?\d{3}[\s.-]?\d{4}(?!\d)"),
    re.compile(r"(?<!\d)\+1[\s.-]?[2-9]\d{2}[\s.-]\d{3}[\s.-]\d{4}(?!\d)"),
    re.compile(r"(?<!\d)[2-9]\d{2}-\d{3}-\d{4}(?!\d)"),
)

# --- Postal / Delivery / Billing Addresses (VN / JP / US) ---
_LABELED_ADDRESS_RE = re.compile(
    r"(?P<label>"
    r"(?:shipping\s+address|delivery\s+address|billing\s+address|ship\s+to|"
    r"địa\s+chỉ\s+(?:giao\s+hàng|nhận\s+hàng|liên\s+hệ)?|giao\s+đến|nơi\s+nhận|"
    r"お届け先(?:住所)?|配送先(?:住所)?|ご住所|住所)"
    r"\s*[:：]\s*)"
    r"(?P<addr>[^\n\r]{6,220})",
    re.IGNORECASE,
)

# Japanese postal code + prefecture address (e.g. 〒150-0001 東京都渋谷区神宮前1-2-3...)
_JP_PREFECTURES = (
    "北海道|青森県|岩手県|宮城県|秋田県|山形県|福島県|茨城県|栃木県|群馬県|"
    "埼玉県|千葉県|東京都|神奈川県|新潟県|富山県|石川県|福井県|山梨県|長野県|"
    "岐阜県|静岡県|愛知県|三重県|滋賀県|京都府|大阪府|兵庫県|奈良県|和歌山県|"
    "鳥取県|島根県|岡山県|広島県|山口県|徳島県|香川県|愛媛県|高知県|福岡県|"
    "佐賀県|長崎県|熊本県|大分県|宮崎県|鹿児島県|沖縄県"
)
# Protect public utility / civic机构 names (e.g. 東京都水道局, 大阪府企業庁, 神奈川県下水道局)
_JP_UTILITY_GUARD = (
    r"(?!水道局|下水道|電力|ガス|税|庁|企業庁|銀行|信用金庫|郵便局|警察|消防|年金|健康保険)"
)
_JP_ADDRESS_RE = re.compile(
    rf"(?:〒\s*\d{{3}}[-ー－]\d{{4}}\s*)?"
    rf"(?:{_JP_PREFECTURES})"
    rf"\s?{_JP_UTILITY_GUARD}"
    rf"[^\n\r<>,\t|\" ]{{1,14}}[市区町村郡]"
    rf"\s?{_JP_UTILITY_GUARD}"
    rf"[^\n\r<>,\t|\"]{{0,30}}?"
    rf"(?:[0-9０-９]+[-ー－−][0-9０-９]+(?:[-ー－−][0-9０-９]+)?|"
    rf"[0-9０-９]+丁目(?:[0-9０-９]+番(?:[0-9０-９]+号)?)?)"
    rf"(?:[^\n\r<>,\t|\"]{{0,20}})?"
)
_JP_POSTAL_ONLY_RE = re.compile(r"〒\s*\d{3}[-ー－]\d{4}")

# Vietnamese unlabeled street + ward/district/city address (protects utility bureaus)
_VN_ADDRESS_RE = re.compile(
    r"(?:số\s+|so\s+)?\d{1,4}[A-Za-z]?(?:/\d{1,4})?\s+"
    r"(?!cấp\s+nước|cap\s+nuoc|điện\s+lực|dien\s+luc|ngân\s+hàng|ngan\s+hang)"
    r"[^\n\r,\t|\"]{2,40},\s*"
    r"(?:(?:P\.|Phường|Phuong|Xã|Xa|Thị\s+trấn|Thi\s+tran)\s*[^\n\r,\t|\"]{1,40},\s*)?"
    r"(?:Q\.|Quận|Quan|Huyện|Huyen|Thị\s+xã|Thi\s+xa|TP\.|Thành\s+phố|Thanh\s+pho)"
    r"[^\n\r\t|\"]{1,60}",
    re.IGNORECASE,
)

# US street address with state + ZIP
_US_ADDRESS_RE = re.compile(
    r"\b\d{1,5}\s+[A-Za-z0-9.'\s]{2,50}\b"
    r"(?:Street|St\.?|Avenue|Ave\.?|Road|Rd\.?|Boulevard|Blvd\.?|Drive|Dr\.?|"
    r"Lane|Ln\.?|Way|Court|Ct\.?|Place|Pl\.?)"
    r"(?:,?\s*(?:Apt|Suite|Ste|Unit|#)\s*[A-Za-z0-9-]+)?"
    r",\s*[A-Za-z\s]{2,30},\s*[A-Z]{2}\s+\d{5}(?:-\d{4})?\b",
    re.IGNORECASE,
)

# Public utility / civic bureau names that must NEVER be stripped as personal addresses
_PUBLIC_UTILITY_ENTITY_RE = re.compile(
    r"(?:水道局|下水道|電力|ガス|主税局|税務署|企業庁|県庁|都庁|府庁|市役所|区役所|"
    r"cấp\s+nước|cap\s+nuoc|điện\s+lực|dien\s+luc|thoát\s+nước|\bevn\b|sawaco)",
    re.IGNORECASE,
)

_PURE_DATE_CELL_RE = re.compile(
    r"^\s*(?:\d{4}[-/年.]\d{1,2}[-/月.]\d{1,2}日?|\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4})"
    r"(?:[T\s]+\d{1,2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?)?\s*$"
)
_PURE_AMOUNT_CELL_RE = re.compile(
    r"^\s*[+-]?(?:[¥￥₫$€£]\s*)?\d{1,3}(?:[,.]\d{3})*(?:\.\d+)?(?:\s*(?:円|yen|jpy|vnd|vnđ|đ|₫|usd|eur|gbp))?\s*$",
    re.IGNORECASE,
)
_PURE_ISO_CURRENCY_CELL_RE = re.compile(r"^\s*(?:[A-Z]{3}|-|—|–|N/A)\s*$")


def scrub_text_pii(text: str) -> PiiScrubResult:
    """Deterministically mask PII in plain text across VN, JP, and US formats."""
    if not text:
        return PiiScrubResult(sanitized_text=text)

    out = text
    redactions = 0
    types: set[str] = set()
    card_tokens: list[str] = []

    def _record_card(last4: str) -> str:
        nonlocal redactions
        token = f"[CARD_{last4}]"
        redactions += 1
        types.add("card_number")
        if token not in card_tokens:
            card_tokens.append(token)
        return token

    # 1. Masked payment card numbers (preserve last 4 as [CARD_XXXX])
    def _replace_masked_card(match: re.Match[str]) -> str:
        last4 = match.group(1) or match.group(2)
        return _record_card(last4)

    out = _MASKED_CARD_RE.sub(_replace_masked_card, out)

    # 2. Full unmasked payment card numbers (validated with Luhn)
    def _replace_full_card(match: re.Match[str]) -> str:
        raw = match.group(0)
        digits = re.sub(r"\D", "", raw)
        if _passes_luhn(digits):
            return _record_card(digits[-4:])
        return raw

    out = _FULL_CARD_RE.sub(_replace_full_card, out)

    # 3. Government IDs (CCCD, MyNumber, SSN)
    def _replace_gov_id(match: re.Match[str]) -> str:
        nonlocal redactions
        redactions += 1
        types.add("gov_id")
        return f"{match.group('label')}[GOV_ID]"

    out = _GOV_ID_RE.sub(_replace_gov_id, out)

    # 4. Labeled bank account numbers (preserve label for template parsing)
    def _replace_bank_acct(match: re.Match[str]) -> str:
        nonlocal redactions
        acct_raw = match.group("acct")
        # Avoid false match if it's already a [CARD_XXXX] or currency amount
        if "[CARD_" in acct_raw:
            return match.group(0)
        redactions += 1
        types.add("bank_account")
        return f"{match.group('label')}[BANK_ACCOUNT]"

    out = _BANK_ACCOUNT_LABELED_RE.sub(_replace_bank_acct, out)

    # 5. Email addresses
    def _replace_email(_match: re.Match[str]) -> str:
        nonlocal redactions
        redactions += 1
        types.add("email")
        return "[EMAIL]"

    out = _EMAIL_RE.sub(_replace_email, out)

    # 6. Labeled delivery / billing / shipping addresses
    def _replace_labeled_addr(match: re.Match[str]) -> str:
        nonlocal redactions
        addr_val = match.group("addr").strip()
        if addr_val == "[ADDRESS]":
            return match.group(0)
        redactions += 1
        types.add("address")
        return f"{match.group('label')}[ADDRESS]"

    out = _LABELED_ADDRESS_RE.sub(_replace_labeled_addr, out)

    # 7. Unlabeled JP / VN / US addresses
    for addr_re in (_JP_ADDRESS_RE, _VN_ADDRESS_RE, _US_ADDRESS_RE, _JP_POSTAL_ONLY_RE):

        def _replace_addr(match: re.Match[str]) -> str:
            nonlocal redactions
            matched_text = match.group(0)
            if _PUBLIC_UTILITY_ENTITY_RE.search(matched_text) and "〒" not in matched_text:
                return matched_text
            redactions += 1
            types.add("address")
            return "[ADDRESS]"

        out = addr_re.sub(_replace_addr, out)

    # 8. Phone numbers across VN / JP / US
    for phone_re in _PHONE_PATTERNS:

        def _replace_phone(_match: re.Match[str]) -> str:
            nonlocal redactions
            redactions += 1
            types.add("phone")
            return "[PHONE]"

        out = phone_re.sub(_replace_phone, out)

    return PiiScrubResult(
        sanitized_text=out,
        redactions_count=redactions,
        redaction_types=sorted(types),
        card_last4_tokens=card_tokens,
    )


def scrub_tabular_cell(value: str, *, column_role: str = "generic") -> PiiScrubResult:
    """Scrub PII in a single tabular cell in isolation according to its semantic column role.

    - Never crosses cell boundaries (commas, quotes, tabs).
    - Skips address/phone regexes on pure Date / Amount / ISO Currency cells.
    - Preserves merchant brand prefix before ` - ` when the branch suffix contains an address.
    - Protects Japanese and Vietnamese public utility / civic entity names.
    """
    if not value or not value.strip():
        return PiiScrubResult(sanitized_text=value)

    role = (column_role or "generic").strip().lower()

    # Pure structural columns (dates, amounts, currency codes) never contain personal addresses
    if role in ("date", "amount", "currency"):
        return PiiScrubResult(sanitized_text=value)

    if _PURE_DATE_CELL_RE.match(value) or _PURE_ISO_CURRENCY_CELL_RE.match(value):
        return PiiScrubResult(sanitized_text=value)

    # Transaction IDs (10-24 digit bank references) must not be mangled as phones or addresses,
    # though emails or valid Luhn card numbers are still defensively redacted.
    if role == "id":
        redactions = 0
        types: set[str] = set()
        card_tokens: list[str] = []
        out = value

        def _rep_email(_m: re.Match[str]) -> str:
            nonlocal redactions
            redactions += 1
            types.add("email")
            return "[EMAIL]"

        out = _EMAIL_RE.sub(_rep_email, out)

        def _rep_card(m: re.Match[str]) -> str:
            nonlocal redactions
            raw = m.group(0)
            digits = re.sub(r"\D", "", raw)
            if _passes_luhn(digits):
                token = f"[CARD_{digits[-4:]}]"
                redactions += 1
                types.add("card_number")
                if token not in card_tokens:
                    card_tokens.append(token)
                return token
            return raw

        out = _FULL_CARD_RE.sub(_rep_card, out)
        return PiiScrubResult(
            sanitized_text=out,
            redactions_count=redactions,
            redaction_types=sorted(types),
            card_last4_tokens=card_tokens,
        )

    # Generic pure formatted money amount (with currency symbol/comma separators)
    if role == "generic" and _PURE_AMOUNT_CELL_RE.match(value):
        digits_only = re.sub(r"\D", "", value)
        if not _passes_luhn(digits_only):
            return PiiScrubResult(sanitized_text=value)

    # Merchant cells formatted as "<Brand> - <Branch / Address>": scrub each side independently
    # so a branch address in the suffix NEVER eats into the brand name!
    if role == "merchant" and " - " in value:
        brand_part, sep, branch_part = value.partition(" - ")
        res_brand = scrub_text_pii(brand_part)
        res_branch = scrub_text_pii(branch_part)
        merged_types = sorted(set(res_brand.redaction_types) | set(res_branch.redaction_types))
        merged_cards = list(res_brand.card_last4_tokens)
        for tok in res_branch.card_last4_tokens:
            if tok not in merged_cards:
                merged_cards.append(tok)
        return PiiScrubResult(
            sanitized_text=f"{res_brand.sanitized_text}{sep}{res_branch.sanitized_text}",
            redactions_count=res_brand.redactions_count + res_branch.redactions_count,
            redaction_types=merged_types,
            card_last4_tokens=merged_cards,
        )

    return scrub_text_pii(value)


def scrub_html_pii(raw_html: str) -> PiiScrubResult:
    """Scrub PII in HTML while preserving DOM structure, CSS classes, IDs, and tags.

    Removes `<script>` tags and HTML comments, redacts PII in text/tail nodes and
    `mailto:` / `tel:` links, and returns clean HTML ready for CSS/XPath template matching.
    """
    if not raw_html or not raw_html.strip():
        return PiiScrubResult(sanitized_text=raw_html or "")

    parser = lxml_html.HTMLParser(remove_comments=True, remove_pis=True)
    try:
        doc = lxml_html.fromstring(raw_html, parser=parser)
    except Exception:
        # Fallback to plain text scrubbing if HTML is severely malformed
        return scrub_text_pii(raw_html)

    # Drop executable script/iframe/object elements defensively
    dangerous = doc.xpath("//script | //iframe | //object | //embed")
    if isinstance(dangerous, list):
        for bad_el in dangerous:
            if isinstance(bad_el, lxml_html.HtmlElement):
                parent = bad_el.getparent()
                if parent is not None:
                    parent.remove(bad_el)

    total_redactions = 0
    all_types: set[str] = set()
    all_card_tokens: list[str] = []

    def _merge(res: PiiScrubResult) -> str:
        nonlocal total_redactions
        total_redactions += res.redactions_count
        all_types.update(res.redaction_types)
        for tok in res.card_last4_tokens:
            if tok not in all_card_tokens:
                all_card_tokens.append(tok)
        return res.sanitized_text

    for el in doc.iter():
        if el.text:
            el.text = _merge(scrub_text_pii(el.text))
        if el.tail:
            el.tail = _merge(scrub_text_pii(el.tail))

        href = el.attrib.get("href")
        if href:
            href_lower = href.strip().lower()
            if href_lower.startswith("mailto:"):
                el.attrib["href"] = "mailto:[EMAIL]"
                total_redactions += 1
                all_types.add("email")
            elif href_lower.startswith("tel:"):
                el.attrib["href"] = "tel:[PHONE]"
                total_redactions += 1
                all_types.add("phone")

    sanitized_html = lxml_html.tostring(doc, encoding="unicode", method="html")
    return PiiScrubResult(
        sanitized_text=sanitized_html,
        redactions_count=total_redactions,
        redaction_types=sorted(all_types),
        card_last4_tokens=all_card_tokens,
    )
