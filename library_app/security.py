"""Security helpers shared by authentication routes."""

from collections import defaultdict, deque
from threading import Lock
from time import monotonic


class LoginRateLimiter:
    """A small process-local limiter for login attempts by source address."""

    def __init__(self, limit=60, window_seconds=60):
        self.limit = limit
        self.window_seconds = window_seconds
        self._attempts = defaultdict(deque)
        self._lock = Lock()

    def allow(self, key):
        now = monotonic()
        with self._lock:
            attempts = self._attempts[key]
            while attempts and now - attempts[0] >= self.window_seconds:
                attempts.popleft()
            if len(attempts) >= self.limit:
                return False
            attempts.append(now)
            return True

    def clear(self, key):
        with self._lock:
            self._attempts.pop(key, None)

