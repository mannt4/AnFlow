"""DOM structural fingerprinting and email domain extraction for template matching."""

from __future__ import annotations

import hashlib
import re
from email.utils import parseaddr

from lxml import html as lxml_html

_DYNAMIC_ID_RE = re.compile(r"\d{3,}|[0-9a-f]{8,}", re.IGNORECASE)


def extract_sender_domain(sender: str) -> str:
    """Extract normalized lowercase sender domain from an email From header."""
    _, addr = parseaddr(sender or "")
    candidate = (addr or sender or "").strip().lower()
    if "@" in candidate:
        return candidate.rsplit("@", 1)[1].strip("> ")
    return candidate or "unknown.local"


def compute_dom_structure_hash(raw_html: str) -> str:
    """Compute a deterministic SHA-256 fingerprint of an email's structural HTML skeleton.

    Two emails from the same bank with different transaction amounts/dates/merchants
    produce the exact same hash, whereas a bank HTML layout redesign changes the hash.
    """
    if not raw_html or not raw_html.strip():
        return hashlib.sha256(b"plain_text_only").hexdigest()

    parser = lxml_html.HTMLParser(remove_comments=True, remove_pis=True)
    try:
        doc = lxml_html.fromstring(raw_html, parser=parser)
    except Exception:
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
