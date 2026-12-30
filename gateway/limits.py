"""Per-user rate limiting: a sliding one-minute window, in memory.

Daily request and token caps live in the database, because they have to survive
a restart. The per-minute window does not: after a restart a user simply gets a
fresh minute, which is the right trade for something this small.
"""
import threading
import time
from collections import deque


class RateLimiter:
    def __init__(self, per_minute, clock=time.monotonic):
        self.per_minute = per_minute
        self.clock = clock
        self._lock = threading.Lock()
        self._hits = {}

    def check(self, key):
        """Return None if the request may proceed, else seconds to wait."""
        if self.per_minute <= 0:
            return None
        now = self.clock()
        with self._lock:
            window = self._hits.setdefault(key, deque())
            while window and now - window[0] > 60:
                window.popleft()
            if len(window) >= self.per_minute:
                return max(1, int(60 - (now - window[0])) + 1)
            window.append(now)
            return None

    def reset(self, key=None):
        with self._lock:
            if key is None:
                self._hits.clear()
            else:
                self._hits.pop(key, None)
