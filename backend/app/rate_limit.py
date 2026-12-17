import time
from collections import deque
from threading import Lock


class InMemoryRateLimiter:
    """Process-local guard with bounded key storage; shared quotas live in Supabase."""
    def __init__(self, max_keys: int = 20_000) -> None:
        self._requests: dict[str, deque[float]] = {}
        self._windows: dict[str, int] = {}
        self._max_keys = max_keys
        self._next_sweep = 0.0
        self._lock = Lock()

    def _purge(self, now: float) -> None:
        for key, bucket in list(self._requests.items()):
            window = self._windows.get(key, 60)
            while bucket and now - bucket[0] >= window:
                bucket.popleft()
            if not bucket:
                self._requests.pop(key, None)
                self._windows.pop(key, None)

    def allow(self, key: str, limit: int, window_seconds: int) -> bool:
        now = time.monotonic()
        with self._lock:
            if now >= self._next_sweep:
                self._purge(now)
                self._next_sweep = now + 60
            bucket = self._requests.get(key)
            if bucket is None:
                if len(self._requests) >= self._max_keys:
                    self._purge(now)
                if len(self._requests) >= self._max_keys:
                    return False
                bucket = deque()
                self._requests[key] = bucket
                self._windows[key] = window_seconds
            elif self._windows.get(key) != window_seconds:
                bucket.clear()
                self._windows[key] = window_seconds
            while bucket and now - bucket[0] >= window_seconds:
                bucket.popleft()
            if len(bucket) >= limit:
                return False
            bucket.append(now)
            return True


limiter = InMemoryRateLimiter()

