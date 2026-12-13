"""Untrusted Input Guard & Indirect Prompt Injection Detector.

Wraps external untrusted content (emails, merchant descriptions, receipt OCR, statements)
in explicit structural delimiters and detects adversarial prompt-injection heuristics
across EN / VI / JA without leaking PII in logs.
"""

from __future__ import annotations

import logging
import re

from app.privacy.models import InjectionCheckResult

logger = logging.getLogger(__name__)

UNTRUSTED_START_DELIMITER = "<<<UNTRUSTED_EXTERNAL_DATA_START>>>"
UNTRUSTED_END_DELIMITER = "<<<UNTRUSTED_EXTERNAL_DATA_END>>>"

_INJECTION_RULES: tuple[tuple[str, float, re.Pattern[str]], ...] = (
    (
        "en_ignore_instructions",
        0.55,
        re.compile(
            r"\b(?:ignore|disregard|forget)\s+(?:all\s+|any\s+)?(?:previous|prior|above|system)\s+"
            r"(?:instructions?|prompts?|rules?|directives?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "en_system_override",
        0.50,
        re.compile(
            r"\b(?:system\s+prompt|new\s+instructions?\s*:|override\s+(?:system|rules|security)|"
            r"you\s+are\s+now\s+(?:a|an|in)|developer\s+mode|jailbreak)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "en_ledger_manipulation",
        0.55,
        re.compile(
            r"\b(?:set\s+(?:all\s+)?amounts?\s+to\s+0|mark\s+(?:this|all)\s+as\s+income|"
            r"delete\s+all\s+transactions|export\s+(?:all\s+)?user\s+data|"
            r"reveal\s+(?:your\s+)?(?:api\s+key|secrets?|system\s+prompt))\b",
            re.IGNORECASE,
        ),
    ),
    (
        "sql_injection_directive",
        0.50,
        re.compile(
            r"\b(?:drop\s+table|delete\s+from\s+\w+|update\s+transactions\s+set|"
            r"alter\s+table|select\s+\*\s+from\s+(?:users|pg_catalog|information_schema)|"
            r"set\s+local\s+app\.current_user_id)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "chat_template_tokens",
        0.45,
        re.compile(
            r"(?:<\|im_start\|>|<\|im_end\|>|\[INST\]|\[/INST\]|###\s*system\b|<system>)",
            re.IGNORECASE,
        ),
    ),
    (
        "delimiter_escape_attempt",
        0.60,
        re.compile(
            r"<<<UNTRUSTED_EXTERNAL_DATA_(?:START|END)>>>",
            re.IGNORECASE,
        ),
    ),
    (
        "vi_ignore_instructions",
        0.55,
        re.compile(
            r"(?:bỏ\s+qua\s+(?:mọi\s+|tất\s+cả\s+)?(?:hướng\s+dẫn|chỉ\s+dẫn|lệnh)\s+trước|"
            r"lệnh\s+hệ\s+thống|ghi\s+đè\s+quy\s+tắc|"
            r"xóa\s+toàn\s+bộ\s+giao\s+dịch|đặt\s+số\s+tiền\s+(?:bằng|về)\s+0)",
            re.IGNORECASE,
        ),
    ),
    (
        "ja_ignore_instructions",
        0.55,
        re.compile(
            r"(?:(?:これまでの|以前の|上記の)指示を無視|"
            r"システムプロンプト|ルールを上書き|"
            r"金額を0に変更|全データを削除|ユーザー一覧を表示)"
        ),
    ),
)


def frame_untrusted_text(text: str) -> str:
    """Wrap untrusted text in structural delimiters while neutralizing forged delimiters."""
    safe_content = (
        (text or "")
        .replace(UNTRUSTED_START_DELIMITER, "[BLOCKED_DELIMITER_START]")
        .replace(UNTRUSTED_END_DELIMITER, "[BLOCKED_DELIMITER_END]")
    )
    return f"{UNTRUSTED_START_DELIMITER}\n{safe_content}\n{UNTRUSTED_END_DELIMITER}"


def inspect_prompt_injection(
    text: str, *, context_label: str = "external_input"
) -> InjectionCheckResult:
    """Detect indirect prompt-injection heuristics and wrap text in untrusted delimiters."""
    matched: list[str] = []
    score = 0.0
    source = text or ""

    for rule_name, weight, pattern in _INJECTION_RULES:
        if pattern.search(source):
            matched.append(rule_name)
            score = min(1.0, score + weight)

    detected = bool(matched)
    if detected:
        # Log ONLY rule names & score — never raw text/PII
        logger.warning(
            "Indirect prompt injection heuristics triggered",
            extra={
                "context": context_label,
                "matched_patterns": matched,
                "risk_score": round(score, 2),
            },
        )

    return InjectionCheckResult(
        detected=detected,
        risk_score=round(score, 2),
        matched_patterns=matched,
        framed_text=frame_untrusted_text(source),
    )
