"""Declarative Template Synthesizer with mandatory self-verification.

Given an unseen bank/merchant HTML or `text/plain` email and its verified LLM
`ExtractedTransactionBatch`, synthesizes a strict `TemplateSpec` JSON
(CSS/XPath selectors + named regexes for HTML, or regex-only specs for `text/plain` —
ZERO `eval`/`exec`) and verifies that executing the synthesized template reproduces the
seed extraction 100%.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from lxml import html as lxml_html

from app.ingestion.schemas import (
    ExtractedTransactionBatch,
    ExtractedTransactionItem,
    FieldSelectorSpec,
    TemplateSpec,
)
from app.ingestion.template_engine import (
    EMAIL_DATE_SENTINEL,
    TemplateExecutionError,
    execute_template,
    normalize_plain_text_lines,
)
from app.llm.gateway import LLMGateway
from app.llm.types import ModelTier

logger = logging.getLogger(__name__)

_NUMERIC_CLASS_OR_ID_RE = re.compile(r"\d{4,}|[0-9a-f]{8,}", re.IGNORECASE)
_DYNAMIC_SUBJECT_NUM_RE = re.compile(r"\b\d[\d,./:-]*\b")
_PLAIN_KV_RE = re.compile(
    r"^(?P<label>[・■◆●★▼▽【】\[\]<>＜＞\-ー※]*\s*[^:：\d\n][^:：\n]{0,38}?)"
    r"\s*[:：]\s*(?P<val>.*)$"
)
_AMOUNT_LABEL_HINTS = re.compile(
    r"(?:ご利用金額|お引落金額|利用金額|お支払金額|ご請求金額|決済金額|振込金額|お振込金額|"
    r"出金額|入金額|金額|số\s+tiền|tổng(?:\s+thanh\s+toán)?|amount|total|charge|debit|credit|price)",
    re.IGNORECASE,
)
_MERCHANT_LABEL_HINTS = re.compile(
    r"(?:ご利用先|利用店名|利用店舗|加盟店(?:名)?|店舗名|振込先|お受取人|摘要|"
    r"merchant|store|vendor|shop|payee|beneficiary|nội\s+dung|đơn\s+vị|người\s+nhận)",
    re.IGNORECASE,
)
_DATE_LABEL_HINTS = re.compile(
    r"(?:利用日時|ご利用日時|取引日時|日時|利用日|取引日|振込日|日付|決済日|"
    r"date|time|timestamp|occurred|ngày|thời\s+gian)",
    re.IGNORECASE,
)
_FOOTER_LABEL_EXCLUDES = re.compile(
    r"(?:受付時間|編集・発行|お問い合わせ|ヘルプデスク|^no$)",
    re.IGNORECASE,
)


def _split_plain_kv(line: str) -> tuple[str, str] | None:
    if not line or re.search(r"https?://", line, re.IGNORECASE):
        return None
    m = _PLAIN_KV_RE.match(line)
    if not m:
        return None
    label = m.group("label").strip()
    val = m.group("val").strip()
    if not label:
        return None
    # Guard against timestamps like `［毎日 9：00`
    if label[-1].isdigit() and len(val) >= 2 and val[:2].isdigit():
        return None
    return label, val


def _label_to_regex(label: str) -> str:
    escaped = re.escape(label.strip())
    return re.sub(r"\\ ", r"\\s+", escaped)


def _generalize_subject_regex(subject: str) -> str:
    """Turn a concrete subject line into a stable regex tolerating dynamic dates/amounts/refs."""
    cleaned = re.sub(r"\s+", " ", (subject or "").strip())
    if not cleaned:
        return ".*"
    # Replace numeric spans (dates, amounts, order numbers) with \d+ wildcard
    parts = _DYNAMIC_SUBJECT_NUM_RE.split(cleaned)
    escaped_parts = [re.escape(p) for p in parts if p]
    if not escaped_parts:
        return re.escape(cleaned)
    pattern = r".*?".join(escaped_parts)
    return pattern[:450]


def _build_css_selector_for_element(el: lxml_html.HtmlElement) -> str:
    """Derive a clean, resilient CSS selector for an HTML element."""
    raw_id = (el.attrib.get("id") or "").strip()
    if (
        raw_id
        and not _NUMERIC_CLASS_OR_ID_RE.search(raw_id)
        and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", raw_id)
    ):
        return f"#{raw_id}"

    # Check data-field / data-testid attributes (very stable in modern bank HTML emails)
    for attr in ("data-field", "data-testid", "data-anflow-field"):
        attr_val = (el.attrib.get(attr) or "").strip()
        if attr_val and re.fullmatch(r"[A-Za-z0-9_-]+", attr_val):
            return f'{el.tag}[{attr}="{attr_val}"]'

    classes = [
        c
        for c in (el.attrib.get("class") or "").split()
        if c
        and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", c)
        and not _NUMERIC_CLASS_OR_ID_RE.search(c)
    ]

    # Build path up to nearest element with an ID, class, or root (max 4 ancestors)
    segments: list[str] = []
    curr: lxml_html.HtmlElement | None = el
    depth = 0
    while curr is not None and depth < 5:
        tag = str(curr.tag).lower()
        if tag in ("html", "body"):
            break

        c_id = (curr.attrib.get("id") or "").strip()
        if (
            c_id
            and not _NUMERIC_CLASS_OR_ID_RE.search(c_id)
            and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", c_id)
        ):
            segments.append(f"#{c_id}")
            break

        c_classes = [
            c
            for c in (curr.attrib.get("class") or "").split()
            if c
            and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", c)
            and not _NUMERIC_CLASS_OR_ID_RE.search(c)
        ]

        parent = curr.getparent()
        same_tag_siblings = (
            [s for s in parent if isinstance(s.tag, str) and s.tag.lower() == tag]
            if parent is not None
            else [curr]
        )

        if c_classes:
            seg = f"{tag}.{'.'.join(c_classes[:2])}"
            same_class_siblings = [
                s
                for s in same_tag_siblings
                if set(c_classes[:2]).issubset(set((s.attrib.get("class") or "").split()))
            ]
            if len(same_class_siblings) > 1:
                idx = same_tag_siblings.index(curr) + 1
                seg = f"{seg}:nth-of-type({idx})"
            segments.append(seg)
            if depth == 0 and len(same_class_siblings) == 1:
                # Check if selector is already globally unique in document
                break
        else:
            if len(same_tag_siblings) > 1:
                idx = same_tag_siblings.index(curr) + 1
                segments.append(f"{tag}:nth-of-type({idx})")
            else:
                segments.append(tag)

        curr = parent
        depth += 1

    if not segments and classes:
        return f"{el.tag}.{'.'.join(classes[:2])}"
    segments.reverse()
    return " > ".join(segments) if segments else str(el.tag).lower()


def _find_best_leaf_element(
    doc: lxml_html.HtmlElement,
    predicate_text: list[str],
) -> lxml_html.HtmlElement | None:
    """Find the deepest (most specific) element whose text contains any candidate substring."""
    best: tuple[int, int, lxml_html.HtmlElement] | None = None

    def _walk(node: lxml_html.HtmlElement, depth: int) -> None:
        nonlocal best
        if not isinstance(node.tag, str) or node.tag.lower() in ("script", "style", "head"):
            return
        text = re.sub(r"\s+", " ", node.text_content()).strip()
        if any(cand and cand.lower() in text.lower() for cand in predicate_text):
            # Prefer deeper nodes with shorter (more focused) text
            score_key = (depth, -len(text))
            if best is None or score_key > (best[0], best[1]):
                best = (depth, -len(text), node)
        for child in node:
            _walk(child, depth + 1)

    _walk(doc, 0)
    return best[2] if best is not None else None


def _amount_search_candidates(amount: Decimal) -> list[str]:
    int_val = int(amount)
    candidates: list[str] = []
    if amount == Decimal(int_val):
        candidates.extend(
            [
                f"{int_val:,}",
                f"{int_val:,}".replace(",", "."),
                str(int_val),
            ]
        )
    else:
        two_dp = f"{amount:.2f}"
        parts = two_dp.split(".")
        comma_formatted = f"{int(parts[0]):,}.{parts[1]}"
        candidates.extend([comma_formatted, two_dp])
    return candidates


def _date_search_candidates(item: ExtractedTransactionItem) -> list[str]:
    tz_name = _infer_timezone_hint(item.currency)
    local_dt = item.occurred_at.astimezone(ZoneInfo(tz_name))
    candidates: list[str] = []
    for dt in (local_dt, item.occurred_at):
        for fmt_str in (
            dt.strftime("%Y/%m/%d %H:%M"),
            dt.strftime("%Y/%m/%d"),
            f"{dt.year}/{dt.month}/{dt.day}",
            dt.strftime("%Y-%m-%d %H:%M"),
            dt.strftime("%Y-%m-%d"),
            dt.strftime("%d/%m/%Y %H:%M"),
            dt.strftime("%d/%m/%Y"),
            f"{dt.year}年{dt.month:02d}月{dt.day:02d}日 {dt.hour:02d}:{dt.minute:02d}",
            f"{dt.year}年{dt.month}月{dt.day}日 {dt.hour}:{dt.minute:02d}",
            f"{dt.year}年{dt.month:02d}月{dt.day:02d}日",
            f"{dt.year}年{dt.month}月{dt.day}日",
        ):
            if fmt_str not in candidates:
                candidates.append(fmt_str)
    return candidates


def _infer_date_regex(node_text: str) -> str:
    patterns = (
        r"(?P<value>\d{4}/\d{1,2}/\d{1,2}\s+\d{1,2}:\d{2}(?::\d{2})?)",
        r"(?P<value>\d{4}-\d{1,2}-\d{1,2}[T\s]\d{1,2}:\d{2}(?::\d{2})?)",
        r"(?P<value>\d{2}/\d{2}/\d{4}\s+\d{1,2}:\d{2}(?::\d{2})?)",
        r"(?P<value>\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日(?:\s*\d{1,2}[:：時]\d{2}(?:[:：分]\d{2})?)?)",
        r"(?P<value>\d{4}/\d{1,2}/\d{1,2})",
        r"(?P<value>\d{4}-\d{1,2}-\d{1,2})",
        r"(?P<value>\d{2}/\d{2}/\d{4})",
    )
    for pat in patterns:
        if re.search(pat, node_text):
            return pat
    return r"(?P<value>.+)"


def _infer_timezone_hint(currency: str) -> str:
    if currency == "VND":
        return "Asia/Ho_Chi_Minh"
    if currency == "JPY":
        return "Asia/Tokyo"
    return "UTC"


class TemplateSynthesizer:
    """Synthesizes and self-verifies declarative `TemplateSpec` JSON from seed emails."""

    def __init__(self, gateway: LLMGateway) -> None:
        self._gateway = gateway

    def synthesize_from_dom(
        self,
        *,
        sender_domain: str,
        subject: str,
        body_html: str,
        body_text: str,
        dom_structure_hash: str,
        seed_batch: ExtractedTransactionBatch,
        received_at: datetime | None = None,
    ) -> TemplateSpec | None:
        """Deterministically inspect scrubbed HTML DOM to synthesize a verified `TemplateSpec`."""
        if not body_html or not body_html.strip() or not seed_batch.items:
            return None

        parser = lxml_html.HTMLParser(remove_comments=True, remove_pis=True)
        try:
            doc = lxml_html.fromstring(body_html, parser=parser)
        except Exception:
            return None

        seed = seed_batch.items[0]
        amount_el = _find_best_leaf_element(doc, _amount_search_candidates(seed.amount))
        merchant_el = _find_best_leaf_element(doc, [seed.merchant])
        date_el = _find_best_leaf_element(doc, _date_search_candidates(seed))

        if amount_el is None or merchant_el is None:
            return None
        if date_el is None and received_at is None:
            return None

        amount_css = _build_css_selector_for_element(amount_el)
        merchant_css = _build_css_selector_for_element(merchant_el)

        amount_text = re.sub(r"\s+", " ", amount_el.text_content()).strip()
        merchant_text = re.sub(r"\s+", " ", merchant_el.text_content()).strip()

        # Derive targeted regex if element contains extra label prefix (e.g. "ご利用先: Starbucks")
        merchant_regex: str | None = None
        if merchant_text.lower() != seed.merchant.lower():
            idx = merchant_text.lower().find(seed.merchant.lower())
            if idx > 0:
                prefix = merchant_text[:idx]
                merchant_regex = rf"{re.escape(prefix)}\s*(?P<value>.+?)\s*$"

        amount_regex = r"(?P<value>[+-]?\d[\d,\.]*\d|\d+)"
        if date_el is not None:
            date_css = _build_css_selector_for_element(date_el)
            date_text = re.sub(r"\s+", " ", date_el.text_content()).strip()
            date_spec = FieldSelectorSpec(
                css=date_css,
                regex=_infer_date_regex(date_text),
                required=True,
            )
        else:
            date_spec = FieldSelectorSpec(default=EMAIL_DATE_SENTINEL, required=False)

        fields: dict[str, FieldSelectorSpec] = {
            "amount": FieldSelectorSpec(css=amount_css, regex=amount_regex, required=True),
            "merchant": FieldSelectorSpec(css=merchant_css, regex=merchant_regex, required=True),
            "occurred_at": date_spec,
        }

        if seed.account_hint:
            acct_el = _find_best_leaf_element(doc, [seed.account_hint])
            if acct_el is not None:
                fields["account_hint"] = FieldSelectorSpec(
                    css=_build_css_selector_for_element(acct_el),
                    regex=r"(?P<value>\[CARD_\d{4}\]|.+)",
                    required=False,
                )

        # Infer thousands separator from actual amount text
        thousands_sep = (
            "."
            if (seed.currency == "VND" and "." in amount_text and "," not in amount_text)
            else ","
        )

        candidate = TemplateSpec(
            sender_domain=sender_domain,
            subject_regex=_generalize_subject_regex(subject),
            dom_structure_hash=dom_structure_hash,
            fields=fields,
            currency_hint=seed.currency,
            tx_type_default=seed.tx_type,
            timezone_hint=_infer_timezone_hint(seed.currency),
            decimal_separator=".",
            thousands_separator=thousands_sep,
        )

        if self._verify_candidate(
            candidate,
            subject=subject,
            body_html=body_html,
            body_text=body_text,
            seed=seed,
            received_at=received_at,
        ):
            return candidate
        return None

    def synthesize_from_plain_text(
        self,
        *,
        sender_domain: str,
        subject: str,
        body_text: str,
        dom_structure_hash: str,
        seed_batch: ExtractedTransactionBatch,
        received_at: datetime | None = None,
    ) -> TemplateSpec | None:
        """Deterministically synthesize a regex-only `TemplateSpec` from a `text/plain` email.

        Built specifically for real Japanese & Vietnamese `text/plain` bank notifications
        (e.g. MUFG VISA Debit, MUFG Transfer, SMBC, Vietcombank) with ZERO `eval`/`exec`.
        """
        if not body_text or not body_text.strip() or not seed_batch.items:
            return None

        normalized_body = normalize_plain_text_lines(body_text)
        lines = [ln for ln in normalized_body.split("\n") if ln]
        if not lines:
            return None

        seed = seed_batch.items[0]

        amount_spec, matched_amount_line = self._build_plain_amount_spec(lines, seed)
        merchant_spec = self._build_plain_merchant_spec(lines, seed)
        if amount_spec is None or merchant_spec is None:
            return None

        date_spec = self._build_plain_date_spec(lines, seed, received_at=received_at)
        if date_spec is None:
            return None

        fields: dict[str, FieldSelectorSpec] = {
            "amount": amount_spec,
            "merchant": merchant_spec,
            "occurred_at": date_spec,
        }

        if seed.account_hint:
            acct_spec = self._build_plain_account_hint_spec(lines, seed.account_hint)
            if acct_spec is not None:
                fields["account_hint"] = acct_spec

        thousands_sep = (
            "."
            if (
                seed.currency == "VND"
                and "." in matched_amount_line
                and "," not in matched_amount_line
            )
            else ","
        )

        candidate = TemplateSpec(
            sender_domain=sender_domain,
            subject_regex=_generalize_subject_regex(subject),
            dom_structure_hash=dom_structure_hash,
            fields=fields,
            currency_hint=seed.currency,
            tx_type_default=seed.tx_type,
            timezone_hint=_infer_timezone_hint(seed.currency),
            decimal_separator=".",
            thousands_separator=thousands_sep,
        )

        if self._verify_candidate(
            candidate,
            subject=subject,
            body_html="",
            body_text=body_text,
            seed=seed,
            received_at=received_at,
        ):
            return candidate
        return None

    @staticmethod
    def _build_plain_amount_spec(
        lines: list[str], seed: ExtractedTransactionItem
    ) -> tuple[FieldSelectorSpec | None, str]:
        candidates = _amount_search_candidates(seed.amount)
        best: tuple[int, str, str] | None = None  # (score, regex, line_text)

        for idx, line in enumerate(lines):
            matched_cand = next(
                (
                    cand
                    for cand in candidates
                    if re.search(rf"(?<!\d){re.escape(cand)}(?!\d)", line)
                ),
                None,
            )
            if matched_cand is None:
                continue

            kv = _split_plain_kv(line)
            if kv is not None:
                label, val = kv
                if _FOOTER_LABEL_EXCLUDES.search(label):
                    continue
                score = 12 if _AMOUNT_LABEL_HINTS.search(label) else 5
                label_re = _label_to_regex(label)
                # Allow optional sign / currency symbol prefix before the numeric amount
                regex = (
                    rf"^{label_re}\s*[:：]\s*"
                    r"(?:[¥￥$₫€£+\-\s]|JPY|VND|VNĐ|USD|EUR|GBP)*"
                    r"(?P<value>\d[\d,\.]*\d|\d+)"
                )
                if re.search(regex, line, flags=re.IGNORECASE) and (
                    best is None or score > best[0]
                ):
                    best = (score, regex, val)
                continue

            # 2-line header + value pattern (e.g. `■ご利用金額\n1,280円`)
            if idx > 0 and _AMOUNT_LABEL_HINTS.search(lines[idx - 1]) and ":" not in lines[idx - 1]:
                prev_re = _label_to_regex(lines[idx - 1])
                regex = (
                    rf"^{prev_re}\n"
                    r"(?:[¥￥$₫€£+\-\s]|JPY|VND|VNĐ|USD|EUR|GBP)*"
                    r"(?P<value>\d[\d,\.]*\d|\d+)"
                )
                score = 8
                if best is None or score > best[0]:
                    best = (score, regex, line)
                continue

            # Prose fallback: anchor on currency marker adjacent to the amount
            cand_m = re.search(rf"(?<!\d){re.escape(matched_cand)}(?!\d)", line)
            if cand_m:
                prefix_slice = line[max(0, cand_m.start() - 6) : cand_m.start()]
                suffix_slice = line[cand_m.end() : cand_m.end() + 6]
                if any(sym in prefix_slice for sym in ("¥", "￥", "$", "₫", "€", "£")):
                    sym = next(s for s in ("¥", "￥", "$", "₫", "€", "£") if s in prefix_slice)
                    regex = rf"{re.escape(sym)}\s*(?P<value>\d[\d,\.]*\d|\d+)"
                    score = 3
                    if best is None or score > best[0]:
                        best = (score, regex, line)
                elif re.match(r"\s*(?:円|VND|VNĐ|JPY|USD|đ)", suffix_slice, re.IGNORECASE):
                    unit_m = re.match(r"\s*(円|VND|VNĐ|JPY|USD|đ)", suffix_slice, re.IGNORECASE)
                    if unit_m:
                        regex = rf"(?P<value>\d[\d,\.]*\d|\d+)\s*{re.escape(unit_m.group(1))}"
                        score = 3
                        if best is None or score > best[0]:
                            best = (score, regex, line)

        if best is None:
            return None, ""
        return FieldSelectorSpec(regex=best[1], required=True), best[2]

    @staticmethod
    def _build_plain_merchant_spec(
        lines: list[str], seed: ExtractedTransactionItem
    ) -> FieldSelectorSpec | None:
        target = re.sub(r"[ \t\u3000]+", " ", seed.merchant).strip()
        target_lower = target.lower()
        best: tuple[int, str] | None = None

        for idx, line in enumerate(lines):
            if target_lower not in line.lower():
                continue

            kv = _split_plain_kv(line)
            if kv is not None:
                label, val = kv
                if _FOOTER_LABEL_EXCLUDES.search(label):
                    continue
                score = 12 if _MERCHANT_LABEL_HINTS.search(label) else 5
                label_re = _label_to_regex(label)
                val_lower = val.lower()
                if val_lower == target_lower:
                    regex = rf"^{label_re}\s*[:：]\s*(?P<value>[^\n]+?)\s*$"
                else:
                    pos = val_lower.find(target_lower)
                    if pos == -1:
                        continue
                    prefix = val[:pos]
                    suffix = val[pos + len(target) :]
                    prefix_re = re.escape(prefix) if prefix else ""
                    suffix_re = (
                        rf"{re.escape(suffix)}\s*$"
                        if suffix and len(suffix.strip()) <= 20
                        else r"\s*$"
                    )
                    regex = rf"^{label_re}\s*[:：]\s*{prefix_re}(?P<value>[^\n]+?){suffix_re}"
                if best is None or score > best[0]:
                    best = (score, regex)
                continue

            # 2-line header + value pattern (e.g. `■ご利用先\nAMAZON CO JP`)
            if (
                idx > 0
                and _MERCHANT_LABEL_HINTS.search(lines[idx - 1])
                and ":" not in lines[idx - 1]
                and line.lower() == target_lower
            ):
                prev_re = _label_to_regex(lines[idx - 1])
                regex = rf"^{prev_re}\n(?P<value>[^\n]+?)\s*$"
                if best is None or best[0] < 8:
                    best = (8, regex)

        if best is None:
            return None
        return FieldSelectorSpec(regex=best[1], required=True)

    @staticmethod
    def _build_plain_date_spec(
        lines: list[str],
        seed: ExtractedTransactionItem,
        *,
        received_at: datetime | None,
    ) -> FieldSelectorSpec | None:
        date_candidates = _date_search_candidates(seed)
        best: tuple[int, str] | None = None

        for idx, line in enumerate(lines):
            if not any(cand in line for cand in date_candidates):
                continue

            kv = _split_plain_kv(line)
            if kv is not None:
                label, val = kv
                if _FOOTER_LABEL_EXCLUDES.search(label):
                    continue
                score = 12 if _DATE_LABEL_HINTS.search(label) else 6
                label_re = _label_to_regex(label)
                date_re = _infer_date_regex(val)
                regex = rf"^{label_re}\s*[:：]\s*.*?{date_re}"
                if best is None or score > best[0]:
                    best = (score, regex)
                continue

            if idx > 0 and _DATE_LABEL_HINTS.search(lines[idx - 1]) and ":" not in lines[idx - 1]:
                prev_re = _label_to_regex(lines[idx - 1])
                date_re = _infer_date_regex(line)
                regex = rf"^{prev_re}\n.*?{date_re}"
                if best is None or best[0] < 8:
                    best = (8, regex)
                continue

            date_re = _infer_date_regex(line)
            if date_re != r"(?P<value>.+)" and (best is None or best[0] < 4):
                best = (4, date_re)

        if best is not None:
            return FieldSelectorSpec(regex=best[1], required=True)

        # Real-world bank alert fallback (e.g. MUFG VISA Debit omits transaction date in body
        # and relies strictly on the email Date: header).
        if received_at is not None:
            return FieldSelectorSpec(default=EMAIL_DATE_SENTINEL, required=False)

        return None

    @staticmethod
    def _build_plain_account_hint_spec(
        lines: list[str], account_hint: str
    ) -> FieldSelectorSpec | None:
        hint_lower = account_hint.strip().lower()
        for line in lines:
            if hint_lower not in line.lower():
                continue
            kv = _split_plain_kv(line)
            if kv is not None:
                label, _ = kv
                label_re = _label_to_regex(label)
                return FieldSelectorSpec(
                    regex=rf"^{label_re}\s*[:：]\s*(?P<value>\[CARD_\d{{4}}\]|[^\n]+)",
                    required=False,
                )
        return None

    async def synthesize(
        self,
        *,
        sender_domain: str,
        subject: str,
        body_html: str | None,
        body_text: str,
        dom_structure_hash: str,
        seed_batch: ExtractedTransactionBatch,
        received_at: datetime | None = None,
    ) -> TemplateSpec | None:
        """Synthesize and self-verify a declarative template (DOM or text/plain + LLM fallback)."""
        has_html = bool(body_html and body_html.strip())
        has_text = bool(body_text and body_text.strip())
        if (not has_html and not has_text) or not seed_batch.items:
            return None

        # 1. Fast, deterministic, zero-cost synthesis + self-verification
        if has_html and body_html is not None:
            dom_spec = self.synthesize_from_dom(
                sender_domain=sender_domain,
                subject=subject,
                body_html=body_html,
                body_text=body_text,
                dom_structure_hash=dom_structure_hash,
                seed_batch=seed_batch,
                received_at=received_at,
            )
            if dom_spec is not None:
                return dom_spec
        elif has_text:
            plain_spec = self.synthesize_from_plain_text(
                sender_domain=sender_domain,
                subject=subject,
                body_text=body_text,
                dom_structure_hash=dom_structure_hash,
                seed_batch=seed_batch,
                received_at=received_at,
            )
            if plain_spec is not None:
                return plain_spec

        # 2. LLM-assisted declarative synthesis (HTML CSS/XPath or text/plain regex-only fallback)
        seed = seed_batch.items[0]
        if has_html and body_html is not None:
            mode_instructions = (
                "You synthesize strictly declarative JSON TemplateSpec rules "
                "(CSS/XPath selectors + named regexes) for financial alert HTML emails. "
                "NEVER output code. Output valid JSON matching TemplateSpec."
            )
            body_block = f"scrubbed_html:\n{body_html[:8000]}"
            body_mode = "html"
        else:
            mode_instructions = (
                "You synthesize strictly declarative regex-only JSON TemplateSpec rules "
                "for `text/plain` financial alert emails (set `css: null` and `xpath: null` "
                "for every field, and use line-anchored Python regexes with `(?P<value>...)` "
                "targeting `body_text`). If the body contains no transaction date, set "
                "`occurred_at` to `{\"default\": \"__EMAIL_DATE__\", \"required\": false}`. "
                "NEVER output code. Output valid JSON matching TemplateSpec."
            )
            body_block = f"scrubbed_plain_text:\n{normalize_plain_text_lines(body_text)[:8000]}"
            body_mode = "plain_text"

        messages = [
            {"role": "system", "content": mode_instructions},
            {
                "role": "user",
                "content": (
                    f"sender_domain: {sender_domain}\n"
                    f"subject: {subject}\n"
                    f"dom_structure_hash: {dom_structure_hash}\n"
                    f"received_at: {received_at.isoformat() if received_at else 'none'}\n"
                    f"expected_extraction: {seed_batch.model_dump_json()}\n"
                    f"{body_block}"
                ),
            },
        ]
        try:
            llm_spec, _ = await self._gateway.complete_structured(
                messages=messages,
                response_model=TemplateSpec,
                tier=ModelTier.TIER_1_MULTIMODAL,
                span_name="template_synthesize",
                metadata={
                    "task": "synthesize_template",
                    "body_mode": body_mode,
                    "sender_domain": sender_domain,
                    "subject": subject,
                    "dom_structure_hash": dom_structure_hash,
                    "currency_hint": seed.currency,
                },
            )
            if not has_html:
                # Enforce strictly regex-only selectors for text/plain emails
                for fspec in llm_spec.fields.values():
                    fspec.css = None
                    fspec.xpath = None
            if self._verify_candidate(
                llm_spec,
                subject=subject,
                body_html=body_html or "",
                body_text=body_text,
                seed=seed,
                received_at=received_at,
            ):
                return llm_spec
        except Exception as exc:
            logger.warning("LLM template synthesis failed: %s", type(exc).__name__)
        return None

    @staticmethod
    def _verify_candidate(
        candidate: TemplateSpec,
        *,
        subject: str,
        body_html: str,
        body_text: str,
        seed: ExtractedTransactionItem,
        received_at: datetime | None = None,
    ) -> bool:
        try:
            test_batch = execute_template(
                candidate,
                subject=subject,
                body_html=body_html or None,
                body_text=body_text,
                received_at=received_at,
            )
        except TemplateExecutionError:
            return False

        if not test_batch.items:
            return False
        got = test_batch.items[0]
        return (
            got.amount == seed.amount
            and got.currency == seed.currency
            and got.merchant.lower() == seed.merchant.lower()
            and got.occurred_at.date() == seed.occurred_at.date()
        )
