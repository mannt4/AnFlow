"""Lightweight sliding-window in-memory rate limiter for guest onboarding abuse protection."""

from __future__ import annotations

import math
import time
from collections import defaultdict, deque

from fastapi import Request


class SlidingWindowRateLimiter:
    """In-process sliding-window rate limiter (zero external Redis dependency)."""

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def check_and_record(
        self,
        key: str,
        *,
        limit: int,
        window_seconds: int,
        now: float | None = None,
    ) -> tuple[bool, int]:
        """Check whether `key` is within quota; record hit if allowed.

        Returns `(allowed, retry_after_seconds)`.
        """
        ts = time.monotonic() if now is None else now
        cutoff = ts - float(window_seconds)
        bucket = self._hits[key]

        while bucket and bucket[0] <= cutoff:
            bucket.popleft()

        if len(bucket) >= limit:
            oldest = bucket[0]
            retry_after = max(1, math.ceil((oldest + float(window_seconds)) - ts))
            return False, retry_after

        bucket.append(ts)
        return True, 0

    def reset(self, key: str | None = None) -> None:
        """Clear recorded hits (all keys or one key; useful in tests)."""
        if key is None:
            self._hits.clear()
        else:
            self._hits.pop(key, None)


def extract_client_ip(request: Request) -> str:
    """Resolve best-effort client IP for abuse rate limiting."""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        first_hop = forwarded.split(",", 1)[0].strip()
        if first_hop:
            return first_hop[:128]
    if request.client and request.client.host:
        return str(request.client.host)[:128]
    return "unknown"


# Process-wide singletons (beta single-instance deployment)
guest_session_limiter = SlidingWindowRateLimiter()
onboarding_analyze_limiter = SlidingWindowRateLimiter()
