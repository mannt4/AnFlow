"""OTP, 2FA, Login Alert & Password Reset Email Dropper (VN / JP / EN).

Detects security/authentication emails locally and drops them before persistence or LLM calls,
while carefully avoiding false positives on legitimate transaction emails whose security
footers warn users not to share OTPs.
"""

from __future__ import annotations

import re

# Strong subject indicators across EN / VI / JA
_SUBJECT_OTP_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "en_otp_subject",
        re.compile(
            r"\b(?:"
            r"one[- ]?time\s+(?:password|passcode|code|pin)|"
            r"verification\s+code|security\s+code|authentication\s+code|"
            r"login\s+(?:code|alert|verification|notification)|"
            r"new\s+sign[- ]?in(?:\s+alert|\s+detected)?|"
            r"2fa|two[- ]?factor|multi[- ]?factor|"
            r"reset\s+your\s+password|password\s+reset|change\s+password|"
            r"confirm\s+your\s+(?:login|identity|device)|"
            r"otp(?:\s+code)?|"
            r"passcode"
            r")\b",
            re.IGNORECASE,
        ),
    ),
    (
        "vi_otp_subject",
        re.compile(
            r"(?:"
            r"mã\s+(?:otp|xác\s+thực|xác\s+nhận|bảo\s+mật|truy\s+cập|pin\s+đăng\s+nhập)|"
            r"đặt\s+lại\s+mật\s+khẩu|khôi\s+phục\s+mật\s+khẩu|thay\s+đổi\s+mật\s+khẩu|"
            r"cảnh\s+báo\s+đăng\s+nhập|đăng\s+nhập\s+(?:mới|bất\s+thường|từ\s+thiết\s+bị)|"
            r"xác\s+minh\s+(?:2\s+bước|danh\s+tính|đăng\s+nhập)"
            r")",
            re.IGNORECASE,
        ),
    ),
    (
        "ja_otp_subject",
        re.compile(
            r"(?:"
            r"ワンタイムパスワード|"
            r"認証コード|確認コード|セキュリティコード|本人確認コード|パスコード|"
            r"パスワード(?:再設定|のリセット|変更|初期化)|"
            r"二段階認証|2段階認証|多要素認証|"
            r"ログイン(?:通知|アラート|確認|のお知らせ)|不審なログイン"
            r")"
        ),
    ),
)

# Strong body indicators (code delivery or password reset instructions)
_BODY_OTP_CODE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "en_otp_body_code",
        re.compile(
            r"(?:your\s+(?:one[- ]?time\s+(?:password|passcode|code)|"
            r"verification\s+code|security\s+code|otp|passcode|login\s+code)"
            r"\s*(?:is|:)?\s*\*{0,2}\d{4,8}\*{0,2}|"
            r"use\s+(?:code|otp)\s+\d{4,8}\s+to\s+(?:verify|sign\s+in|log\s+in)|"
            r"click\s+(?:here|the\s+link|below)\s+to\s+reset\s+your\s+password|"
            r"we\s+received\s+a\s+request\s+to\s+reset\s+your\s+password)",
            re.IGNORECASE,
        ),
    ),
    (
        "vi_otp_body_code",
        re.compile(
            r"(?:mã\s+(?:otp|xác\s+thực|xác\s+nhận|bảo\s+mật)\s*(?:của\s+(?:bạn|quý\s+khách)\s*)?(?:là|:)\s*\*{0,2}\d{4,8}\*{0,2}|"
            r"nhập\s+mã\s+\d{4,8}\s+để\s+(?:xác\s+thực|đăng\s+nhập)|"
            r"yêu\s+cầu\s+(?:đặt\s+lại|khôi\s+phục)\s+mật\s+khẩu)",
            re.IGNORECASE,
        ),
    ),
    (
        "ja_otp_body_code",
        re.compile(
            r"(?:(?:ワンタイムパスワード|認証コード|確認コード|セキュリティコード)\s*(?:は|[:：])\s*\*{0,2}\d{4,8}\*{0,2}|"
            r"以下の認証コードを入力してください|"
            r"パスワード(?:の再設定|リセット)(?:手続き|用URL|リンク))"
        ),
    ),
)

# Financial transaction signals used to prevent false drops when an email
# merely mentions "Do not share your OTP" in a security disclaimer footer.
_TRANSACTION_SIGNAL_RE = re.compile(
    r"(?:"
    r"ご利用金額|利用金額|お支払金額|ご請求金額|決済金額|出金|入金|振込完了|"
    r"số\s+tiền\s+giao\s+dịch|biến\s+động\s+số\s+dư|giao\s+dịch\s+thành\s+công|"
    r"số\s+dư\s+hiện\s+tại|tổng\s+thanh\s+toán|"
    r"transaction\s+amount|amount\s+charged|payment\s+received|order\s+total|"
    r"card\s+purchase|debit\s+alert|receipt\s+from"
    r")",
    re.IGNORECASE,
)


def is_otp_or_auth_email(
    subject: str,
    body_text: str,
    body_html: str | None = None,
) -> tuple[bool, str]:
    """Return `(should_drop, reason)` if the email is an OTP, 2FA, login alert, or password reset.

    Never returns True for genuine transaction alerts that only contain an OTP warning footer.
    """
    subject_clean = (subject or "").strip()
    body_clean = (body_text or "").strip()
    if not body_clean and body_html:
        body_clean = re.sub(r"<[^>]+>", " ", body_html)

    # 1. Explicit OTP / auth subject is authoritative — drop immediately.
    for rule_name, pattern in _SUBJECT_OTP_PATTERNS:
        if pattern.search(subject_clean):
            return True, f"otp_auth_subject:{rule_name}"

    # 2. Check body for active OTP code delivery / password reset payload.
    #    If the email clearly contains financial transaction fields (e.g. a receipt
    #    with a security disclaimer footer), avoid false-positive drops.
    has_tx_signal = bool(
        _TRANSACTION_SIGNAL_RE.search(subject_clean) or _TRANSACTION_SIGNAL_RE.search(body_clean)
    )

    for rule_name, pattern in _BODY_OTP_CODE_PATTERNS:
        if pattern.search(body_clean):
            if has_tx_signal and len(body_clean) > 600:
                continue
            return True, f"otp_auth_body:{rule_name}"

    return False, ""
