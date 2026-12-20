"""In-memory per-station rate limiter and privacy-safe idempotency cache."""

from __future__ import annotations

import hashlib
import time
from collections import OrderedDict
from collections.abc import Callable


class RateLimiter:
    """Fixed-window per-station rate limiter (default 1 minute window)."""

    def __init__(
        self,
        limit: int,
        window_seconds: int = 60,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._limit = max(1, limit)
        self._window = max(1, window_seconds)
        self._clock = clock
        self._buckets: dict[str, tuple[int, int]] = {}

    def allow(self, station_id: str) -> tuple[bool, int]:
        """Return ``(allowed, retry_after_seconds)``."""
        now = self._clock()
        window_id = int(now // self._window)
        prev = self._buckets.get(station_id)
        if prev is None or prev[0] != window_id:
            self._buckets[station_id] = (window_id, 1)
            self._prune(window_id)
            return True, 0
        count = prev[1]
        if count >= self._limit:
            retry_after = max(1, int(((window_id + 1) * self._window) - now))
            return False, retry_after
        self._buckets[station_id] = (window_id, count + 1)
        return True, 0

    def _prune(self, current_window: int) -> None:
        if len(self._buckets) <= 1024:
            return
        stale = [key for key, (win, _count) in self._buckets.items() if win < current_window]
        for key in stale:
            del self._buckets[key]


class IdempotencyCache:
    """Bounded TTL cache mapping ``sha256(station:key) -> status_code`` (no payloads stored)."""

    def __init__(
        self,
        ttl_seconds: int = 600,
        max_keys: int = 10_000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl = max(1, ttl_seconds)
        self._max_keys = max(1, max_keys)
        self._clock = clock
        self._entries: OrderedDict[str, tuple[float, int]] = OrderedDict()

    @staticmethod
    def _digest(station_id: str, key: str) -> str:
        return hashlib.sha256(f"{station_id}:{key}".encode()).hexdigest()

    def get(self, station_id: str, key: str) -> int | None:
        digest = self._digest(station_id, key)
        entry = self._entries.get(digest)
        if entry is None:
            return None
        expires_at, status_code = entry
        if expires_at <= self._clock():
            self._entries.pop(digest, None)
            return None
        self._entries.move_to_end(digest)
        return status_code

    def set(self, station_id: str, key: str, status_code: int) -> None:
        now = self._clock()
        digest = self._digest(station_id, key)
        self._entries[digest] = (now + self._ttl, status_code)
        self._entries.move_to_end(digest)
        while len(self._entries) > self._max_keys:
            self._entries.popitem(last=False)
        # Drop expired head entries lazily.
        while self._entries:
            oldest_key, (expires_at, _status) = next(iter(self._entries.items()))
            if expires_at > now:
                break
            self._entries.pop(oldest_key, None)
