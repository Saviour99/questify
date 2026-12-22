"""In-memory per-IP limit that protects the free AI quota (per process)."""
import threading
import time
from collections import deque


class RateLimiter:
    def __init__(self, limits=((5, 600), (20, 86400)), max_keys=10_000):
        self.limits = limits  # (hits, window in seconds)
        self.max_keys = max_keys
        self._hits = {}
        self._lock = threading.Lock()

    def allow(self, key, now=None):
        now = time.monotonic() if now is None else now
        longest = max(window for _, window in self.limits)
        with self._lock:
            if len(self._hits) >= self.max_keys and key not in self._hits:
                self._hits = {k: v for k, v in self._hits.items() if v and now - v[-1] < longest}
                if len(self._hits) >= self.max_keys:
                    return False
            hits = self._hits.setdefault(key, deque())
            while hits and now - hits[0] >= longest:
                hits.popleft()
            for count, window in self.limits:
                if sum(1 for t in hits if now - t < window) >= count:
                    return False
            hits.append(now)
            return True

    def reset(self):
        with self._lock:
            self._hits.clear()
