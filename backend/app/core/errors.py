"""Structured HTTP exceptions carrying machine-readable error codes alongside detail strings."""

from __future__ import annotations

from typing import Any


class StructuredHTTPException(Exception):
    """HTTP error rendered as `{"detail": ..., "code": ..., ...extra}` JSON."""

    def __init__(
        self,
        *,
        status_code: int,
        detail: str,
        code: str,
        extra: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
        self.code = code
        self.extra = dict(extra or {})
        self.headers = dict(headers or {})
