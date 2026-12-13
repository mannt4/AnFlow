"""Gmail Forwarding Confirmation Interceptor.

Detects official Google forwarding verification emails (`forwarding-noreply@google.com`)
across EN / VI / JA, extracts the confirmation URL and code for the user's onboarding UI,
and instructs the pipeline to drop the raw email payload immediately.
"""

from __future__ import annotations

import re
from email.utils import parseaddr

from app.privacy.models import GmailVerificationInfo

GMAIL_FORWARDING_SENDERS: frozenset[str] = frozenset(
    {
        "forwarding-noreply@google.com",
        "no-reply@notify.proton.me",
        "notify@proton.me",
        "no-reply@proton.me",
    }
)

_VERIFY_URL_RE = re.compile(
    r"https://(?:"
    r"(?:mail-settings|isolated\.mail|mail)\.google\.com/mail/vf-[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]+"
    r"|(?:account|mail)\.proton\.me/[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]*forward[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]*"
    r")",
    re.IGNORECASE,
)

# Confirmation code patterns across EN, VI, and JA Gmail templates
_VERIFY_CODE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:confirmation\s+code|verification\s+code|mã\s+xác\s+nhận|確認コード)"
        r"\s*[:：#]?\s*(\d{6,12})\b",
        re.IGNORECASE,
    ),
    re.compile(r"\(#(\d{6,12})\)"),
)

_FORWARDING_TARGET_RE = re.compile(
    r"\b([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b",
    re.IGNORECASE,
)

_FORWARDING_SUBJECT_RE = re.compile(
    r"(?:gmail\s+forwarding\s+confirmation|"
    r"proton\s+mail\s+forwarding|"
    r"confirm\s+(?:your\s+)?email\s+forwarding|"
    r"xác\s+nhận\s+chuyển\s+tiếp\s+gmail|"
    r"gmail\s*転送の確認|"
    r"forwarding\s+confirmation)",
    re.IGNORECASE,
)


def extract_sender_email(sender: str) -> str:
    """Extract normalized lowercase email address from an RFC 5322 From header."""
    _, addr = parseaddr(sender or "")
    return addr.strip().lower()


def detect_gmail_forwarding_verification(
    sender: str,
    subject: str,
    body_text: str,
    body_html: str | None = None,
) -> GmailVerificationInfo | None:
    """Detect Google Gmail forwarding confirmation email and extract verification URL/code.

    Returns `None` for any non-Gmail-forwarding email.
    """
    sender_addr = extract_sender_email(sender)
    is_official_sender = sender_addr in GMAIL_FORWARDING_SENDERS
    if not is_official_sender:
        return None

    combined = "\n".join(part for part in (subject, body_text, body_html or "") if part)

    # Confirm it looks like a forwarding confirmation email (URL, code, or subject match)
    url_match = _VERIFY_URL_RE.search(combined)
    confirmation_url = url_match.group(0).rstrip(".,);>'\"") if url_match else None

    confirmation_code: str | None = None
    for pattern in _VERIFY_CODE_PATTERNS:
        m = pattern.search(combined)
        if m:
            confirmation_code = m.group(1)
            break

    if (
        not confirmation_url
        and not confirmation_code
        and not _FORWARDING_SUBJECT_RE.search(subject)
    ):
        return None

    # Find forwarding target email if present (excluding provider sender domains)
    forwarding_target: str | None = None
    for target_match in _FORWARDING_TARGET_RE.finditer(combined):
        candidate = target_match.group(1).lower()
        if not candidate.endswith(("@google.com", "@proton.me", "@notify.proton.me")):
            forwarding_target = candidate
            break

    return GmailVerificationInfo(
        confirmation_code=confirmation_code,
        confirmation_url=confirmation_url,
        forwarding_target=forwarding_target,
    )
