"""A small in-process rate limiter for the webhook, file import and administration console endpoints.

SINGLE PROCESS ONLY. Counters live in this process's memory, so with several workers or replicas each
one enforces its own limit and the effective limit is the limit times the number of processes, and a
restart resets every counter. For a multi-process deployment, enforce the limit at the reverse proxy or
gateway as well (see docs/integration/INTEGRATION_SECURITY.md). The key is the caller's network address as seen by the
application (behind a proxy this is the proxy's address unless the server is started with forwarded
header support).

Sliding window: at most `limit` calls per `window` seconds per (bucket, caller).
"""

import threading
import time
from collections import deque
from typing import Callable

from fastapi import Depends, HTTPException, Request, status

from ..config import Settings, get_settings

_MAX_KEYS = 10_000


class RateLimiter:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._hits: dict[tuple[str, str], deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, bucket: str, caller: str, limit: int, window: float = 60.0) -> float | None:
        """Return None when the call may go ahead, or the seconds to wait when it may not."""
        if limit <= 0:
            return None
        now = self._clock()
        key = (bucket, caller)
        with self._lock:
            hits = self._hits.get(key)
            if hits is None:
                if len(self._hits) >= _MAX_KEYS:  # bound memory: drop idle keys first
                    for stale in [k for k, v in self._hits.items() if not v or now - v[-1] >= window]:
                        del self._hits[stale]
                    if len(self._hits) >= _MAX_KEYS:
                        self._hits.clear()
                hits = self._hits[key] = deque()
            while hits and now - hits[0] >= window:
                hits.popleft()
            if len(hits) >= limit:
                return max(window - (now - hits[0]), 0.0)
            hits.append(now)
            return None

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


LIMITER = RateLimiter()


def rate_limited(bucket: str):
    """A dependency that answers 429 with Retry-After once a caller passes the configured limit
    (`ASHA_INTEGRATION_RATE_LIMIT_PER_MINUTE`, 0 turns it off)."""

    def check(request: Request, settings: Settings = Depends(get_settings)) -> None:
        caller = request.client.host if request.client else "unknown"
        wait = LIMITER.allow(bucket, caller, settings.integration_rate_limit_per_minute)
        if wait is not None:
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS, detail="too many requests",
                headers={"Retry-After": str(int(wait) + 1)})

    return check
