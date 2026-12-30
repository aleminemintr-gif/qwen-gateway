"""Prometheus text metrics with no client library."""
import threading
import time


class Metrics:
    def __init__(self):
        self.started = time.time()
        self._lock = threading.Lock()
        self._counters = {}
        self._gauges = {}

    def inc(self, name, labels=None, value=1):
        key = (name, tuple(sorted((labels or {}).items())))
        with self._lock:
            self._counters[key] = self._counters.get(key, 0) + value

    def set(self, name, value, labels=None):
        key = (name, tuple(sorted((labels or {}).items())))
        with self._lock:
            self._gauges[key] = value

    def render(self):
        lines = [
            "# HELP gateway_uptime_seconds Seconds since start.",
            "# TYPE gateway_uptime_seconds gauge",
            "gateway_uptime_seconds %.1f" % (time.time() - self.started),
        ]
        with self._lock:
            for (name, labels), value in sorted(self._gauges.items()):
                lines.append("%s%s %s" % (name, _labels(labels), value))
            for (name, labels), value in sorted(self._counters.items()):
                lines.append("%s%s %s" % (name, _labels(labels), value))
        return "\n".join(lines) + "\n"


def _labels(labels):
    if not labels:
        return ""
    body = ",".join('%s="%s"' % (k, str(v).replace('"', '\\"')) for k, v in labels)
    return "{%s}" % body
