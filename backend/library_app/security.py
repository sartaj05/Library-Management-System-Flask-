"""Security helpers shared by authentication routes."""

from collections import Counter, defaultdict, deque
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


class RateLimitRegistry:
    """Process-local sliding-window limiter with dashboard-friendly counters."""

    def __init__(self, limit=120, window_seconds=60):
        self.limit = int(limit)
        self.window_seconds = int(window_seconds)
        self._buckets = defaultdict(deque)
        self._allowed = Counter()
        self._blocked = Counter()
        self._lock = Lock()

    def allow(self, key):
        now = monotonic()
        with self._lock:
            bucket = self._buckets[key]
            while bucket and now - bucket[0] >= self.window_seconds:
                bucket.popleft()
            if len(bucket) >= self.limit:
                self._blocked[key] += 1
                return False
            bucket.append(now)
            self._allowed[key] += 1
            return True

    def retry_after(self, key):
        with self._lock:
            bucket = self._buckets.get(key)
            if not bucket:
                return self.window_seconds
            return max(1, int(self.window_seconds - (monotonic() - bucket[0])))

    def snapshot(self):
        now = monotonic()
        with self._lock:
            rows = []
            for key, bucket in self._buckets.items():
                while bucket and now - bucket[0] >= self.window_seconds:
                    bucket.popleft()
                if not bucket and not self._blocked[key]:
                    continue
                rows.append({
                    "key": key,
                    "requests": len(bucket),
                    "allowed": self._allowed[key],
                    "blocked": self._blocked[key],
                    "reset_in": max(1, int(self.window_seconds - (now - bucket[0]))) if bucket else 0,
                })
            rows.sort(key=lambda item: (item["blocked"], item["requests"]), reverse=True)
            return rows

