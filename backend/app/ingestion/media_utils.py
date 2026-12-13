"""Magic-byte MIME detection, HEIC conversion & amount guardrails for single receipts."""

from __future__ import annotations

import io
import logging
from decimal import Decimal

from PIL import Image

from app.ingestion.schemas import ExtractedTransactionItem

logger = logging.getLogger(__name__)

_HEIF_BRANDS: frozenset[bytes] = frozenset(
    {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"}
)

_EAN13_PREFIXES: tuple[str, ...] = ("49", "45", "893")

# Currency-aware sanity ceilings (amounts above these route to needs_review)
_ABSURD_AMOUNT_CEILINGS: dict[str, Decimal] = {
    "JPY": Decimal("50000000"),       # 50M JPY
    "VND": Decimal("5000000000"),     # 5B VND
    "KRW": Decimal("500000000"),      # 500M KRW
    "USD": Decimal("500000"),         # 500K USD
    "EUR": Decimal("500000"),
    "GBP": Decimal("500000"),
}
_DEFAULT_ABSURD_CEILING = Decimal("500000000")

_heif_registered = False


def _ensure_heif_registered() -> None:
    global _heif_registered
    if _heif_registered:
        return
    try:
        import pillow_heif

        pillow_heif.register_heif_opener()
        _heif_registered = True
    except Exception as exc:
        logger.debug("pillow_heif unavailable: %s", type(exc).__name__)


def detect_image_mime_from_magic(data: bytes) -> str | None:
    """Infer true image MIME strictly from file magic bytes (never trusting file extensions)."""
    if not data or len(data) < 12:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[4:8] == b"ftyp":
        brand = data[8:12].lower()
        if brand in _HEIF_BRANDS:
            return "image/heic"
        if brand == b"avif":
            return "image/avif"
    return None


def normalize_image_for_vision(
    image_bytes: bytes,
    declared_mime: str | None = None,
) -> tuple[bytes, str]:
    """Resolve true magic-byte MIME and convert `.HEIC`/`.HEIF` to standard JPEG in RAM."""
    if not image_bytes:
        return image_bytes, (declared_mime or "image/png")

    # Preserve synthetic offline test payloads verbatim while fixing MIME from header
    if b"ANFLOW_MOCK_JSON:" in image_bytes:
        magic = detect_image_mime_from_magic(image_bytes)
        return image_bytes, (magic or declared_mime or "image/png")

    magic_mime = detect_image_mime_from_magic(image_bytes)
    if magic_mime in ("image/heic", "image/heif", "image/avif"):
        _ensure_heif_registered()
        try:
            with Image.open(io.BytesIO(image_bytes)) as img:
                rgb = img.convert("RGB")
                out = io.BytesIO()
                rgb.save(out, format="JPEG", quality=92)
                return out.getvalue(), "image/jpeg"
        except Exception as exc:
            logger.warning(
                "HEIC/HEIF conversion failed (%s); passing raw bytes", type(exc).__name__
            )
            return image_bytes, magic_mime

    if magic_mime is not None:
        return image_bytes, magic_mime

    return image_bytes, (declared_mime or "image/png")


def is_ean13_barcode_amount(amount: Decimal) -> bool:
    """Return True if an extracted amount looks like a 13-digit JP/VN EAN/JAN barcode."""
    if not amount.is_finite() or amount <= Decimal("0"):
        return False
    # Only integer-valued numbers can be barcode strings
    if amount != amount.to_integral_value():
        return False
    digits = str(int(amount))
    return len(digits) == 13 and digits.startswith(_EAN13_PREFIXES)


def is_absurd_amount(amount: Decimal, currency: str) -> bool:
    """Return True if an extracted amount exceeds a realistic transaction ceiling."""
    if not amount.is_finite() or amount <= Decimal("0"):
        return True
    ceiling = _ABSURD_AMOUNT_CEILINGS.get(currency.upper(), _DEFAULT_ABSURD_CEILING)
    return amount > ceiling


def apply_amount_guardrails(item: ExtractedTransactionItem) -> ExtractedTransactionItem:
    """Flag suspected EAN-13 barcode misreads or absurd amounts to `needs_review`."""
    meta = dict(item.metadata or {})
    if is_ean13_barcode_amount(item.amount):
        meta["amount_guardrail_triggered"] = True
        meta["guardrail_reason"] = "ean13_barcode_suspected"
        item.confidence = min(item.confidence, 0.25)
        item.metadata = meta
    elif is_absurd_amount(item.amount, item.currency):
        meta["amount_guardrail_triggered"] = True
        meta["guardrail_reason"] = "absurd_amount_ceiling"
        item.confidence = min(item.confidence, 0.35)
        item.metadata = meta
    return item
