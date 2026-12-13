"""DOM & plain-text structural fingerprinting and email domain extraction for template matching."""

from __future__ import annotations

import hashlib
import re
from email.utils import parseaddr

from lxml import html as lxml_html

_DYNAMIC_ID_RE = re.compile(r"\d{3,}|[0-9a-f]{8,}", re.IGNORECASE)
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_CARD_TOKEN_RE = re.compile(r"\[CARD_\d{4}\]")
_DIVIDER_RE = re.compile(r"^[=\-―ー_*~#・]{4,}$")
_GREETING_RE = re.compile(
    r"^(?:(?:dear|hi|hello)\s+.{1,50}[,!:]?|"
    r"(?:kính\s+gửi|thân\s+gửi|xin\s+chào|quý\s+khách)\s+.{1,60}[,!:]?|"
    r"[^\n]{1,40}(?:様|さま))$",
    re.IGNORECASE,
)
_KV_LINE_RE = re.compile(
    r"^(?P<label>[・■◆●★▼▽【】\[\]<>＜＞\-ー※]*\s*[^:：\d\n][^:：\n]{0,38}?)"
    r"\s*(?P<sep>[:：])(?P<val>.*)$"
)
_MERCHANT_HEADER_RE = re.compile(
    r"(?:ご利用先|利用店名|加盟店|店舗名|振込先|お受取人|merchant|store|payee|nội\s+dung|đơn\s+vị)",
    re.IGNORECASE,
)
_DATE_RE = re.compile(
    r"(?:\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日|"
    r"\d{4}[/-]\d{1,2}[/-]\d{1,2}|"
    r"\d{1,2}[/-]\d{1,2}[/-]\d{4})"
)
_TIME_RE = re.compile(r"\b\d{1,2}[:：]\d{2}(?:[:：]\d{2})?\b")
_AMOUNT_RE = re.compile(
    r"(?:[¥￥$₫€£]\s*[+-]?\d[\d,\.]*|"
    r"[+-]?\d[\d,\.]*\s*(?:円|vnđ|vnd|jpy|usd|eur|gbp|₫|đ)(?![A-Za-z]))",
    re.IGNORECASE,
)
_NUMBER_RUN_RE = re.compile(r"[+-]?\d[\d,.\-ー]*\d|\d")


def extract_sender_domain(sender: str) -> str:
    """Extract normalized lowercase sender domain from an email From header."""
    _, addr = parseaddr(sender or "")
    candidate = (addr or sender or "").strip().lower()
    if "@" in candidate:
        return candidate.rsplit("@", 1)[1].strip("> ")
    return candidate or "unknown.local"


def _normalize_plain_text_line(line: str, *, prev_was_merchant_header: bool) -> str:
    """Reduce a single plain-text email line to its static structural token."""
    collapsed = re.sub(r"[ \t\u3000]+", " ", line).strip()
    if not collapsed:
        return ""
    if _DIVIDER_RE.fullmatch(collapsed):
        return "<SEP>"
    if _URL_RE.fullmatch(collapsed):
        return "<URL>"
    if _GREETING_RE.fullmatch(collapsed):
        return "<GREETING>"

    # Replace URLs/emails before KV parsing so `https://` never splits on `:`
    scrubbed = _URL_RE.sub("<URL>", collapsed)
    scrubbed = _EMAIL_RE.sub("<EMAIL>", scrubbed)
    scrubbed = _CARD_TOKEN_RE.sub("[CARD]", scrubbed)

    kv_match = _KV_LINE_RE.match(scrubbed)
    if kv_match:
        raw_label = kv_match.group("label").strip()
        raw_val = kv_match.group("val").strip()
        # Avoid mistaking timestamps like `［毎日 9：00` for KV labels
        looks_like_time = (
            bool(raw_label)
            and raw_label[-1].isdigit()
            and len(raw_val) >= 2
            and raw_val[:2].isdigit()
        )
        if not looks_like_time and raw_label:
            norm_label = _NUMBER_RUN_RE.sub("<NUM>", raw_label).lower()
            norm_label = re.sub(r"\s+", " ", norm_label).strip()
            return f"KV:{norm_label}"

    # If the previous line was a standalone merchant header (e.g. `■ご利用先`), mask value line
    if prev_was_merchant_header and len(scrubbed) <= 80:
        return "<VAL>"

    # Normalize prose lines by stripping dynamic dates, times, amounts, and numeric tokens
    prose = _DATE_RE.sub("<DATE>", scrubbed)
    prose = _TIME_RE.sub("<TIME>", prose)
    prose = _AMOUNT_RE.sub("<AMT>", prose)
    prose = _NUMBER_RUN_RE.sub("<NUM>", prose)
    prose = re.sub(r"\s+", " ", prose).strip().lower()
    return f"TXT:{prose[:120]}"


def compute_plain_text_structure_hash(raw_text: str) -> str:
    """Compute a deterministic SHA-256 fingerprint from the static line-label skeleton.

    Two alerts of the same bank notification type (e.g. two MUFG VISA Debit alerts with different
    customer names, amounts, dates, or merchants) produce the exact same hash, whereas distinct
    email types (e.g. MUFG VISA Debit vs. MUFG Transfer Receipt) or bank label-drift redesigns
    produce distinct hashes.
    """
    if not raw_text or not raw_text.strip():
        return hashlib.sha256(b"plain_text_only").hexdigest()

    tokens: list[str] = ["TEXT_SKELETON_V1"]
    prev_was_merchant_header = False
    for raw_line in raw_text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        tok = _normalize_plain_text_line(
            raw_line,
            prev_was_merchant_header=prev_was_merchant_header,
        )
        if not tok:
            prev_was_merchant_header = False
            continue
        # Deduplicate consecutive <SEP> tokens to stay resilient to minor spacing tweaks
        if tok == "<SEP>" and tokens and tokens[-1] == "<SEP>":
            continue
        tokens.append(tok)
        stripped_raw = re.sub(r"[ \t\u3000]+", " ", raw_line).strip()
        prev_was_merchant_header = (
            tok.startswith("TXT:")
            and bool(_MERCHANT_HEADER_RE.search(stripped_raw))
            and ":" not in stripped_raw
            and "：" not in stripped_raw
        )

    if len(tokens) == 1:
        return hashlib.sha256(b"plain_text_only").hexdigest()

    skeleton = "|".join(tokens)
    return hashlib.sha256(skeleton.encode("utf-8")).hexdigest()


def compute_dom_structure_hash(raw_html: str | None, raw_text: str = "") -> str:
    """Compute a deterministic SHA-256 fingerprint of an email's HTML DOM or plain-text skeleton.

    When `raw_html` is present, hashes the structural HTML DOM skeleton.
    When `raw_html` is empty (e.g. real Japanese `text/plain` bank emails like MUFG VISA Debit),
    hashes the normalized static line-label skeleton of `raw_text`.
    """
    if not raw_html or not raw_html.strip():
        if raw_text and raw_text.strip():
            return compute_plain_text_structure_hash(raw_text)
        return hashlib.sha256(b"plain_text_only").hexdigest()

    parser = lxml_html.HTMLParser(remove_comments=True, remove_pis=True)
    try:
        doc = lxml_html.fromstring(raw_html, parser=parser)
    except Exception:
        if raw_text and raw_text.strip():
            return compute_plain_text_structure_hash(raw_text)
        return hashlib.sha256(b"malformed_html").hexdigest()

    tokens: list[str] = []

    def _walk(node: lxml_html.HtmlElement, depth: int) -> None:
        tag = str(node.tag).lower()
        if tag in ("script", "style", "meta", "link"):
            return

        classes = sorted(
            cls
            for cls in (node.attrib.get("class") or "").split()
            if cls and not _DYNAMIC_ID_RE.search(cls)
        )
        raw_id = (node.attrib.get("id") or "").strip()
        stable_id = raw_id if raw_id and not _DYNAMIC_ID_RE.search(raw_id) else ""

        sig = f"{depth}:{tag}"
        if stable_id:
            sig += f"#{stable_id}"
        if classes:
            sig += "." + ".".join(classes[:4])
        tokens.append(sig)

        for child in node:
            if isinstance(child.tag, str):
                _walk(child, depth + 1)

    _walk(doc, 0)
    skeleton = "|".join(tokens)
    return hashlib.sha256(skeleton.encode("utf-8")).hexdigest()
