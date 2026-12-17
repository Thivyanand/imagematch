import time
from collections import defaultdict, deque
from threading import Lock


class InMemoryRateLimiter:
    """Development-safe limiter; use a shared store for multi-instance deployments."""
    def __init__(self) -> None:
        self._requests: dict[str, deque[float]] = defaultdict(deque)
        self._lock = Lock()

    def allow(self, key: str, limit: int, window_seconds: int) -> bool:
        now = time.monotonic()
        with self._lock:
            bucket = self._requests[key]
            while bucket and now - bucket[0] > window_seconds:
                bucket.popleft()
            if len(bucket) >= limit:
                return False
            bucket.append(now)
            return True


limiter = InMemoryRateLimiter()

