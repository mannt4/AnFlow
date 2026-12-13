"""Webhook HMAC-SHA256 verification and ingest alias extraction helpers."""

from __future__ import annotations

import hashlib
import hmac
import time
from email.utils import parseaddr


def compute_webhook_signature(secret: str, timestamp: str, raw_body: bytes) -> str:
    """Compute canonical `sha256=<hex>` HMAC signature over `<timestamp>.<raw_body>`."""
    signed_payload = f"{timestamp}.".encode() + raw_body
    digest = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def verify_webhook_signature(
    *,
    secret: str,
    timestamp: str | None,
    signature: str | None,
    raw_body: bytes,
    max_skew_seconds: int = 300,
    now_epoch: float | None = None,
) -> tuple[bool, str]:
    """Verify Cloudflare Email Worker HMAC-SHA256 signature and replay window."""
    if not timestamp or not signature:
        return False, "missing_signature_headers"

    try:
        ts_val = int(timestamp.strip())
    except ValueError:
        return False, "invalid_timestamp_format"

    current = int(now_epoch if now_epoch is not None else time.time())
    if abs(current - ts_val) > max_skew_seconds:
        return False, "timestamp_outside_replay_window"

    expected = compute_webhook_signature(secret, str(ts_val), raw_body)
    provided = signature.strip()
    if not provided.startswith("sha256="):
        provided = f"sha256={provided}"

    if not hmac.compare_digest(expected, provided):
        return False, "invalid_hmac_signature"

    return True, "ok"


def extract_ingest_alias(recipient: str) -> str | None:
    """Extract unique alias token from an inbound recipient (e.g. `u_abc@ingest.anflow.app`)."""
    _, addr = parseaddr(recipient or "")
    candidate = (addr or recipient or "").strip().lower()
    if "@" not in candidate:
        return candidate if candidate else None
    local_part = candidate.split("@", 1)[0].strip()
    return local_part or None
