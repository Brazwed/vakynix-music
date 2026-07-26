"""Small in-memory sliding-window rate limiter for music commands."""

from __future__ import annotations

import time
from collections import defaultdict, deque
from collections.abc import Callable


class SlidingWindowLimiter:
    def __init__(self, *, limit: int, window_seconds: float, now: Callable[[], float] | None = None) -> None:
        if limit <= 0:
            raise ValueError("limit deve ser > 0")
        if window_seconds <= 0:
            raise ValueError("window_seconds deve ser > 0")
        self._limit = int(limit)
        self._window = float(window_seconds)
        self._now = now or time.monotonic
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def _prune(self, hits: deque[float], now: float) -> None:
        cutoff = now - self._window
        while hits and hits[0] <= cutoff:
            hits.popleft()

    def _cleanup_empty(self) -> None:
        if len(self._hits) > 1000:
            self._hits = defaultdict(
                deque,
                {key: hits for key, hits in self._hits.items() if hits},
            )

    def allow(self, key: str) -> bool:
        now = self._now()
        hits = self._hits[str(key)]
        self._prune(hits, now)
        if len(hits) >= self._limit:
            return False
        hits.append(now)
        self._cleanup_empty()
        return True

    def can_allow(self, key: str) -> bool:
        """Check capacity without recording a hit."""
        now = self._now()
        hits = self._hits[str(key)]
        self._prune(hits, now)
        return len(hits) < self._limit

    def remaining(self, key: str) -> int:
        now = self._now()
        hits = self._hits[str(key)]
        self._prune(hits, now)
        return max(0, self._limit - len(hits))
