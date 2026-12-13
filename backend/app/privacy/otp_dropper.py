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


# ---------------------------------------------------------------------------
# Non-Transaction Email Filter: Monthly Statement Balance Summaries & Ads
# ---------------------------------------------------------------------------

# Monthly credit-card statement balance-due summaries (NOT individual transactions — ingesting
# these would double-count an entire month's itemized card expenses!).
_STATEMENT_SUMMARY_SUBJECT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "ja_statement_summary",
        re.compile(
            r"(?:"
            r"ご請求金額(?:確定|のご案内|のお知らせ)|"
            r"お支払(?:い)?金額(?:確定|のご案内|のお知らせ)|"
            r"ご利用代金明細(?:書)?(?:確定|のご案内|のお知らせ)|"
            r"請求確定のお知らせ|"
            r"引落(?:し)?金額(?:確定|のご案内|のお知らせ)|"
            r"お引き落とし金額のご案内"
            r")"
        ),
    ),
    (
        "vi_statement_summary",
        re.compile(
            r"(?:"
            r"thông\s+báo\s+sao\s+kê(?:\s+thẻ)?(?:\s+(?:định\s+kỳ|tín\s+dụng|hàng\s+tháng))?|"
            r"bảng\s+sao\s+kê(?:\s+thẻ)?(?:\s+(?:tháng|định\s+kỳ|tín\s+dụng))?|"
            r"thông\s+báo\s+dư\s+nợ\s+(?:sao\s+kê|cuối\s+kỳ)|"
            r"sao\s+kê\s+thẻ\s+tín\s+dụng"
            r")",
            re.IGNORECASE,
        ),
    ),
    (
        "en_statement_summary",
        re.compile(
            r"\b(?:"
            r"your\s+(?:monthly\s+)?statement\s+is\s+ready|"
            r"credit\s+card\s+statement\s+(?:is\s+ready|available|summary)|"
            r"monthly\s+billing\s+statement|"
            r"e[- ]?statement\s+(?:notification|alert|ready)"
            r")\b",
            re.IGNORECASE,
        ),
    ),
)

# Marketing / promotional newsletters (filtered BEFORE Template/LLM to save cost & noise)
_PROMO_SUBJECT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "ja_promo_subject",
        re.compile(
            r"(?:"
            r"キャンペーン(?:のお知らせ|開催中|実施中|のご案内)|"
            r"ポイント(?:最大|山分け|\d+倍|プレゼント)|"
            r"お得な(?:情報|クーポン|お知らせ|キャンペーン)|"
            r"セール(?:開催|のご案内)|"
            r"メールマガジン|メルマガ|"
            r"アンケート(?:のお願い|回答で)"
            r")"
        ),
    ),
    (
        "vi_promo_subject",
        re.compile(
            r"(?:"
            r"ưu\s+đãi(?:\s+(?:đặc\s+biệt|độc\s+quyền|lên\s+đến|tới|tháng))?|"
            r"khuyến\s+mãi|khuyến\s+mại|"
            r"giảm\s+(?:giá\s+)?(?:đến|tới|ngay)\s*\d+%|"
            r"hoàn\s+tiền\s+lên\s+đến|"
            r"mở\s+thẻ\s+ngay|"
            r"tặng\s+(?:ngay\s+)?voucher"
            r")",
            re.IGNORECASE,
        ),
    ),
    (
        "en_promo_subject",
        re.compile(
            r"\b(?:"
            r"special\s+offer|limited[- ]?time\s+offer|flash\s+sale|"
            r"save\s+up\s+to\s+\d+%|earn\s+up\s+to\s+\d+|"
            r"exclusive\s+deal|weekly\s+newsletter|promotional\s+offer|"
            r"unlock\s+\d+%\s+off"
            r")\b",
            re.IGNORECASE,
        ),
    ),
)

# Strong single-transaction alert subjects that must NEVER be false-dropped by promo/summary rules
_SINGLE_TX_SUBJECT_GUARD_RE = re.compile(
    r"(?:"
    r"カード利用のお知らせ|ご利用のお知らせ|デビットカードご利用|ご利用速報|振込完了|"
    r"biến\s+động\s+số\s+dư|giao\s+dịch\s+thành\s+công|thông\s+báo\s+giao\s+dịch|"
    r"transaction\s+alert|card\s+purchase|payment\s+confirmation|your\s+receipt"
    r")",
    re.IGNORECASE,
)


def is_promotional_or_statement_summary_email(
    subject: str,
    body_text: str,
    body_html: str | None = None,
) -> tuple[bool, str]:
    """Return `(should_drop, reason)` for promotional ads or monthly statement balance summaries.

    Runs locally at `$0` BEFORE Template execution or LLM calls to prevent marketing noise and
    monthly statement double-counting, while strictly guarding single-transaction alerts.
    """
    subject_clean = (subject or "").strip()
    if _SINGLE_TX_SUBJECT_GUARD_RE.search(subject_clean):
        return False, ""

    # 1. Monthly billing / statement summary notices (always drop — they summarize a full month)
    for rule_name, pattern in _STATEMENT_SUMMARY_SUBJECT_PATTERNS:
        if pattern.search(subject_clean):
            return True, f"statement_summary:{rule_name}"

    # 2. Promotional / marketing emails (drop unless body clearly carries a single tx receipt)
    body_clean = (body_text or "").strip()
    if not body_clean and body_html:
        body_clean = re.sub(r"<[^>]+>", " ", body_html)

    has_single_tx_fields = bool(
        re.search(
            r"(?:ご利用先|利用店名|加盟店|đơn\s+vị\s+chấp\s+nhận|số\s+tiền\s+giao\s+dịch|"
            r"biến\s+động\s+số\s+dư|amount\s+charged)",
            body_clean,
            re.IGNORECASE,
        )
    )
    if not has_single_tx_fields:
        for rule_name, pattern in _PROMO_SUBJECT_PATTERNS:
            if pattern.search(subject_clean):
                return True, f"promotional_email:{rule_name}"

    return False, ""
