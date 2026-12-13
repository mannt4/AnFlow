"""Unit tests for Layer 1 format-preserving `.eml` anonymizer (`evals/tools/anonymize_eml.py`).

Covers:
1. `text/plain` `ISO-2022-JP` & `UTF-8` (with CRLF + fullwidth-Latin greetings + RFC 2047 Subject).
2. Multipart HTML emails preserving 100% of DOM structure hash (`compute_dom_structure_hash`).
3. Format-preserving amount jitter (+/-17%), uniform date shift (-45d), and interval preservation.
4. Automated Zero-PII Leak Assertion raising `PiiLeakError` and aborting CLI non-zero on leaks.
5. Public CI vs. private holdout split + ground-truth JSON scaffolding.
"""

from __future__ import annotations

import email
import email.header
import json
import sys
from datetime import datetime
from decimal import Decimal
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

import pytest

from app.ingestion.dom_fingerprint import compute_dom_structure_hash

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from evals.tools.anonymize_eml import (  # noqa: E402
    AnonymizeConfig,
    PiiLeakError,
    anonymize_eml_bytes,
    assert_zero_pii_leak,
    decode_mime_header,
    jitter_amount_string,
    main,
    process_path,
)


def _build_iso2022jp_mufg_eml() -> bytes:
    """Construct a realistic ISO-2022-JP `text/plain` MUFG VISA Debit email with CRLF + PII."""
    body = (
        "　ＳＡＭＰＬＥ　ＵＳＥＲ 様\r\n\r\n"
        "三菱ＵＦＪ‐ＶＩＳＡデビットのご利用がありましたので、ご連絡いたします。\r\n\r\n"
        "ご利用金額（円）　  : 1,280\r\n"
        "ご利用先　　　　　　: SEVEN-ELEVEN SHIBUYA\r\n"
        "口座番号: 1234567890\r\n"
        "受付番号　20261105-777\r\n"
        "お問合せ: 090-1234-5678 / sample.real.person@gmail.com\r\n"
        "お届け先住所: 〒150-0001 東京都渋谷区神宮前1-2-3\r\n"
    )
    msg = MIMEText(body, _subtype="plain", _charset="iso-2022-jp")
    msg["From"] = "mail@debit.bk.mufg.jp"
    msg["To"] = "Sample Person <sample.real.person@gmail.com>"
    msg["Delivered-To"] = "sample.real.person@gmail.com"
    msg["Received"] = "from mail.bk.mufg.jp by mx.google.com for <sample.real.person@gmail.com>"
    msg["DKIM-Signature"] = "v=1; a=rsa-sha256; d=debit.bk.mufg.jp; b=secret"
    msg["Date"] = "Thu, 05 Nov 2026 14:30:00 +0900"
    msg["Subject"] = email.header.Header(
        "【三菱ＵＦＪ‐ＶＩＳＡデビット】ご利用のお知らせ", "iso-2022-jp"
    ).encode()
    msg["Message-ID"] = "<real-secret-id-999@debit.bk.mufg.jp>"
    return msg.as_bytes()


def _build_multipart_vietcombank_html_eml() -> bytes:
    """Construct a realistic multipart/alternative UTF-8 Vietnamese bank alert with HTML table."""
    plain = (
        "Kính gửi NGUYEN REAL PERSON,\n"
        "Ngày giao dịch: 15/11/2026 09:45\n"
        "Số tài khoản: 0071001234567\n"
        "Số tiền: -1.250.000 VNĐ\n"
        "Thẻ: ****-****-****-4321\n"
        "Nội dung: HIGHLANDS COFFEE DISTRICT 1\n"
        "SĐT: 0912-345-678\n"
    )
    html = (
        "<html><body><div class='vcb-mail'>"
        "<p class='greet'>Kính gửi NGUYEN REAL PERSON,</p>"
        "<table class='tx-grid'>"
        "<tr><th>Ngày</th><td class='tx-date'>15/11/2026 09:45</td></tr>"
        "<tr><th>Tài khoản</th><td class='tx-acct'>Số tài khoản: 0071001234567</td></tr>"
        "<tr><th>Số tiền</th><td class='tx-amt'>-1.250.000 VNĐ</td></tr>"
        "<tr><th>Thẻ</th><td class='tx-card'>****-****-****-4321</td></tr>"
        "<tr><th>Nội dung</th><td class='tx-merch'>HIGHLANDS COFFEE DISTRICT 1</td></tr>"
        "</table>"
        "<a href='mailto:nguyen.real@gmail.com'>Support</a>"
        "</div></body></html>"
    )
    mp = MIMEMultipart("alternative")
    mp["From"] = "VCBDigibank <alerts@vietcombank.com.vn>"
    mp["To"] = "nguyen.real@gmail.com"
    mp["Date"] = "Sun, 15 Nov 2026 09:45:00 +0700"
    mp["Subject"] = email.header.Header(
        "Vietcombank - Thông báo biến động số dư", "utf-8"
    ).encode()
    mp.attach(MIMEText(plain, "plain", "utf-8"))
    mp.attach(MIMEText(html, "html", "utf-8"))
    return mp.as_bytes()


def test_anonymize_iso2022jp_plain_text_preserves_structure_and_scrubs_all_pii() -> None:
    """ISO-2022-JP CRLF `text/plain` email decodes cleanly, preserves skeleton hash & scrubs PII."""
    raw = _build_iso2022jp_mufg_eml()
    orig_msg = email.message_from_bytes(raw)
    orig_body = (orig_msg.get_payload(decode=True) or b"").decode("iso-2022-jp")  # type: ignore[union-attr]
    orig_hash = compute_dom_structure_hash("", orig_body)

    cfg = AnonymizeConfig(
        seed=42,
        date_shift_days=-45,
        jitter_pct=0.17,
        locale="ja",
        sensitive_terms=[
            "SAMPLE USER",
            "sample.real.person@gmail.com",
            "090-1234-5678",
            "1234567890",
            "150-0001",
            "20261105-777",
        ],
    )
    res = anonymize_eml_bytes(raw, config=cfg, file_key="test_mufg_iso")
    assert res.pii_assertion_passed is True
    assert res.sender == "mail@debit.bk.mufg.jp"
    assert res.body_html is None
    assert "TARO YAMADA様" in res.body_text
    assert "sample.real.person" not in res.body_text.lower()
    assert "090-1234-5678" not in res.body_text
    assert "090-0000-0000" in res.body_text
    assert "test.user@example.invalid" in res.body_text
    assert "0000123456" in res.body_text
    assert "1,280" not in res.body_text  # Amount was jittered

    # Exact plain-text structural hash preserved before vs. after anonymization
    anon_hash = compute_dom_structure_hash("", res.body_text)
    assert anon_hash == orig_hash

    # Date header shifted uniformly by -45 days (Nov 5 -> Sep 21)
    assert res.received_at is not None
    assert res.received_at.strftime("%Y-%m-%d %H:%M") == "2026-09-21 14:30"

    # Stripped transport headers must not exist in serialized output
    anon_msg = email.message_from_bytes(res.anonymized_bytes)
    assert anon_msg["Received"] is None
    assert anon_msg["Delivered-To"] is None
    assert anon_msg["DKIM-Signature"] is None
    assert anon_msg["To"] == "test.user@example.invalid"
    expected_subj = "【三菱ＵＦＪ‐ＶＩＳＡデビット】ご利用のお知らせ"
    assert decode_mime_header(anon_msg["Subject"]) == expected_subj


def test_anonymize_multipart_html_preserves_dom_hash_and_vnd_formatting() -> None:
    """Multipart Vietnamese HTML alert preserves 100% DOM hash, dot thousands, and shifts dates."""
    raw = _build_multipart_vietcombank_html_eml()
    orig_msg = email.message_from_bytes(raw)
    orig_html = ""
    for part in orig_msg.walk():
        if part.get_content_type() == "text/html":
            orig_html = (part.get_payload(decode=True) or b"").decode("utf-8")  # type: ignore[union-attr]

    cfg = AnonymizeConfig(
        seed=7,
        date_shift_days=-45,
        jitter_pct=0.17,
        locale="vi",
        sensitive_terms=[
            "NGUYEN REAL PERSON",
            "nguyen.real@gmail.com",
            "0071001234567",
            "0912-345-678",
            "4321",
        ],
    )
    res = anonymize_eml_bytes(raw, config=cfg, file_key="vcb_html")
    assert res.pii_assertion_passed is True
    assert res.body_html is not None
    assert compute_dom_structure_hash(res.body_html) == compute_dom_structure_hash(orig_html)
    assert "NGUYEN VAN TEST" in res.body_text
    assert "NGUYEN VAN TEST" in res.body_html
    assert "****-****-****-9999" in res.body_html
    assert "mailto:test.user@example.invalid" in res.body_html
    # 15/11/2026 shifted -45 days -> 01/10/2026
    assert "01/10/2026 09:45" in res.body_text
    assert "01/10/2026 09:45" in res.body_html
    # Dot-thousands VND formatting preserved and jittered within +/-17%
    assert "VNĐ" in res.body_html
    assert "1.250.000" not in res.body_html


def test_deterministic_amount_jitter_and_interval_preservation() -> None:
    """Verify amount jitter stays within +/-17%, preserves format, and shifts preserve deltas."""
    cases = [
        ("1,280", "JPY", ","),
        ("3,480", "JPY", ","),
        ("1,250,000", "VND", ","),
        ("1.250.000", "VND", "."),
        ("42.50", "USD", "."),
    ]
    for raw_num, ccy, expected_sep in cases:
        j1 = jitter_amount_string(
            raw_num, seed_key=f"k:{raw_num}", jitter_pct=0.17, currency_hint=ccy
        )
        j2 = jitter_amount_string(
            raw_num, seed_key=f"k:{raw_num}", jitter_pct=0.17, currency_hint=ccy
        )
        assert j1 == j2  # 100% deterministic
        assert j1 != raw_num
        assert expected_sep in j1
        if ccy == "VND" and "." in raw_num:
            orig_clean = raw_num.replace(".", "")
        else:
            orig_clean = raw_num.replace(",", "")
        new_clean = j1.replace(".", "") if (ccy == "VND" and "." in j1) else j1.replace(",", "")
        orig_d = Decimal(orig_clean)
        new_d = Decimal(new_clean)
        rel_diff = abs(new_d - orig_d) / orig_d
        assert rel_diff <= Decimal("0.20")  # +/-17% plus integer rounding step

    # Verify inter-transaction delta is preserved exactly across two shifted emails
    eml1 = MIMEText("Amount: ¥1,000\nDate: 2026/11/10 10:00", "plain", "utf-8")
    eml1["From"] = "alerts@bank.jp"
    eml1["To"] = "user@real.test"
    eml1["Date"] = "Tue, 10 Nov 2026 10:00:00 +0900"
    eml1["Subject"] = "Alert 1"

    eml2 = MIMEText("Amount: ¥2,000\nDate: 2026/11/12 13:30", "plain", "utf-8")
    eml2["From"] = "alerts@bank.jp"
    eml2["To"] = "user@real.test"
    eml2["Date"] = "Thu, 12 Nov 2026 13:30:00 +0900"
    eml2["Subject"] = "Alert 2"

    cfg = AnonymizeConfig(seed=99, date_shift_days=-45)
    r1 = anonymize_eml_bytes(eml1.as_bytes(), config=cfg, file_key="d1")
    r2 = anonymize_eml_bytes(eml2.as_bytes(), config=cfg, file_key="d2")
    assert r1.received_at is not None and r2.received_at is not None
    orig_delta = datetime(2026, 11, 12, 13, 30) - datetime(2026, 11, 10, 10, 0)
    assert (r2.received_at - r1.received_at) == orig_delta


def test_zero_pii_leak_assertion_fails_and_cli_exits_nonzero(tmp_path: Path) -> None:
    """Zero-PII Leak Assertion MUST raise `PiiLeakError` and CLI MUST exit non-zero on leak."""
    # Direct assertion check when a sensitive token survives inside merchant/body text
    leaky = MIMEText("ご利用先: SECRET_CORP_TOKEN_XYZ\nご利用金額: ¥1,000", "plain", "utf-8")
    leaky["From"] = "alerts@bank.jp"
    leaky["To"] = "test.user@example.invalid"
    leaky["Subject"] = "Alert"

    with pytest.raises(PiiLeakError) as exc_info:
        assert_zero_pii_leak(
            leaky.as_bytes(),
            sensitive_terms=["SECRET_CORP_TOKEN_XYZ"],
            allowed_from_emails={"alerts@bank.jp"},
        )
    assert any("sensitive_term_leaked" in f for f in exc_info.value.findings)

    # Fullwidth NFKC variant must also be caught by Zero-PII Leak Assertion
    fw_leaky = MIMEText("ご利用先: ＳＥＣＲＥＴ＿ＴＯＫＥＮ\nご利用金額: ¥1,000", "plain", "utf-8")
    fw_leaky["From"] = "alerts@bank.jp"
    fw_leaky["To"] = "test.user@example.invalid"
    fw_leaky["Subject"] = "Alert"
    with pytest.raises(PiiLeakError):
        assert_zero_pii_leak(
            fw_leaky.as_bytes(),
            sensitive_terms=["SECRET_TOKEN"],
            allowed_from_emails={"alerts@bank.jp"},
        )

    # CLI must return non-zero exit code (2) when --sensitive-terms leaks
    in_eml = tmp_path / "leaky.eml"
    in_eml.write_bytes(leaky.as_bytes())
    out_dir = tmp_path / "out"
    rc = main(
        [
            "--input",
            str(in_eml),
            "--output-dir",
            str(out_dir),
            "--sensitive-terms",
            "SECRET_CORP_TOKEN_XYZ",
        ]
    )
    assert rc == 2
    assert not list(out_dir.glob("*.eml"))


def test_process_path_splits_public_and_private_holdout_with_ground_truth(tmp_path: Path) -> None:
    """Verify batch directory processing splits public CI vs holdout and writes JSON scaffolds."""
    in_dir = tmp_path / "raw"
    pub_dir = tmp_path / "public"
    hold_dir = tmp_path / "holdout"
    in_dir.mkdir()

    (in_dir / "01_mufg.eml").write_bytes(_build_iso2022jp_mufg_eml())
    (in_dir / "02_vcb.eml").write_bytes(_build_multipart_vietcombank_html_eml())

    manifest = process_path(
        input_path=in_dir,
        output_dir=pub_dir,
        holdout_dir=hold_dir,
        holdout_indices={2},
        config=AnonymizeConfig(seed=42, date_shift_days=-45, locale="ja"),
        write_ground_truth=True,
        filename_prefix="bank",
    )
    assert len(manifest) == 2
    assert len(list(pub_dir.glob("*.eml"))) == 1
    assert len(list(pub_dir.glob("*.json"))) == 1
    assert len(list(hold_dir.glob("*.eml"))) == 1
    assert len(list(hold_dir.glob("*.json"))) == 1

    pub_gt = json.loads(next(pub_dir.glob("*.json")).read_text(encoding="utf-8"))
    assert pub_gt["split"] == "public_ci"
    assert pub_gt["pii_assertion_passed"] is True
    assert pub_gt["expected_action"] == "ingested"
    assert len(pub_gt["expected_transactions"]) == 1

    hold_gt = json.loads(next(hold_dir.glob("*.json")).read_text(encoding="utf-8"))
    assert hold_gt["split"] == "private_holdout"
    assert hold_gt["pii_assertion_passed"] is True
