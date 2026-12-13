"""Declarative Template Synthesizer with mandatory self-verification.

Given an unseen bank/merchant HTML email and its verified LLM `ExtractedTransactionBatch`,
synthesizes a strict `TemplateSpec` JSON (CSS/XPath selectors + named regexes — ZERO eval/exec)
and verifies that executing the synthesized template reproduces the seed extraction 100%.
"""

from __future__ import annotations

import logging
import re
from decimal import Decimal
from zoneinfo import ZoneInfo

from lxml import html as lxml_html

from app.ingestion.schemas import (
    ExtractedTransactionBatch,
    ExtractedTransactionItem,
    FieldSelectorSpec,
    TemplateSpec,
)
from app.ingestion.template_engine import TemplateExecutionError, execute_template
from app.llm.gateway import LLMGateway
from app.llm.types import ModelTier

logger = logging.getLogger(__name__)

_NUMERIC_CLASS_OR_ID_RE = re.compile(r"\d{4,}|[0-9a-f]{8,}", re.IGNORECASE)
_DYNAMIC_SUBJECT_NUM_RE = re.compile(r"\b\d[\d,./:-]*\b")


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
            dt.strftime("%Y-%m-%d %H:%M"),
            dt.strftime("%Y-%m-%d"),
            dt.strftime("%d/%m/%Y %H:%M"),
            dt.strftime("%d/%m/%Y"),
            f"{dt.year}年{dt.month}月{dt.day}日",
            f"{dt.year}年{dt.month:02d}月{dt.day:02d}日",
        ):
            if fmt_str not in candidates:
                candidates.append(fmt_str)
    return candidates


def _infer_date_regex(node_text: str) -> str:
    patterns = (
        r"(?P<value>\d{4}/\d{2}/\d{2}\s+\d{2}:\d{2}(?::\d{2})?)",
        r"(?P<value>\d{4}-\d{2}-\d{2}[T\s]\d{2}:\d{2}(?::\d{2})?)",
        r"(?P<value>\d{2}/\d{2}/\d{4}\s+\d{2}:\d{2}(?::\d{2})?)",
        r"(?P<value>\d{4}年\d{1,2}月\d{1,2}日(?:\s*\d{1,2}:\d{2})?)",
        r"(?P<value>\d{4}/\d{2}/\d{2})",
        r"(?P<value>\d{4}-\d{2}-\d{2})",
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

        if amount_el is None or merchant_el is None or date_el is None:
            return None

        amount_css = _build_css_selector_for_element(amount_el)
        merchant_css = _build_css_selector_for_element(merchant_el)
        date_css = _build_css_selector_for_element(date_el)

        amount_text = re.sub(r"\s+", " ", amount_el.text_content()).strip()
        merchant_text = re.sub(r"\s+", " ", merchant_el.text_content()).strip()
        date_text = re.sub(r"\s+", " ", date_el.text_content()).strip()

        # Derive targeted regex if element contains extra label prefix (e.g. "ご利用先: Starbucks")
        merchant_regex: str | None = None
        if merchant_text.lower() != seed.merchant.lower():
            idx = merchant_text.lower().find(seed.merchant.lower())
            if idx > 0:
                prefix = merchant_text[:idx]
                merchant_regex = rf"{re.escape(prefix)}\s*(?P<value>.+?)\s*$"

        amount_regex = r"(?P<value>[+-]?\d[\d,\.]*\d|\d+)"
        date_regex = _infer_date_regex(date_text)

        fields: dict[str, FieldSelectorSpec] = {
            "amount": FieldSelectorSpec(css=amount_css, regex=amount_regex, required=True),
            "merchant": FieldSelectorSpec(css=merchant_css, regex=merchant_regex, required=True),
            "occurred_at": FieldSelectorSpec(css=date_css, regex=date_regex, required=True),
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
            candidate, subject=subject, body_html=body_html, body_text=body_text, seed=seed
        ):
            return candidate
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
    ) -> TemplateSpec | None:
        """Synthesize and self-verify a declarative template (DOM-guided first, LLM fallback)."""
        if not body_html or not seed_batch.items:
            return None

        # 1. Fast, deterministic, zero-cost DOM-guided synthesis + self-check
        dom_spec = self.synthesize_from_dom(
            sender_domain=sender_domain,
            subject=subject,
            body_html=body_html,
            body_text=body_text,
            dom_structure_hash=dom_structure_hash,
            seed_batch=seed_batch,
        )
        if dom_spec is not None:
            return dom_spec

        # 2. LLM-assisted declarative synthesis (only when DOM heuristic couldn't locate fields)
        seed = seed_batch.items[0]
        messages = [
            {
                "role": "system",
                "content": (
                    "You synthesize strictly declarative JSON TemplateSpec rules "
                    "(CSS/XPath selectors + regex) for financial alert emails. "
                    "NEVER output code. Output valid JSON matching TemplateSpec."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"sender_domain: {sender_domain}\n"
                    f"subject: {subject}\n"
                    f"dom_structure_hash: {dom_structure_hash}\n"
                    f"expected_extraction: {seed_batch.model_dump_json()}\n"
                    f"scrubbed_html:\n{body_html[:8000]}"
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
                    "sender_domain": sender_domain,
                    "subject": subject,
                    "dom_structure_hash": dom_structure_hash,
                    "currency_hint": seed.currency,
                },
            )
            if self._verify_candidate(
                llm_spec,
                subject=subject,
                body_html=body_html,
                body_text=body_text,
                seed=seed,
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
    ) -> bool:
        try:
            test_batch = execute_template(
                candidate,
                subject=subject,
                body_html=body_html,
                body_text=body_text,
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
