"""Small dependency-free metrics registry for operational endpoints."""

from collections import Counter
from threading import Lock


class MetricsRegistry:
    def __init__(self):
        self._lock = Lock()
        self._requests = Counter()
        self._durations = Counter()

    def observe_request(self, method, path, status, duration_ms):
        key = (method, path, int(status))
        with self._lock:
            self._requests[key] += 1
            self._durations[path] += float(duration_ms)

    def prometheus(self):
        lines = [
            "# HELP library_http_requests_total Total HTTP requests handled by the application.",
            "# TYPE library_http_requests_total counter",
        ]
        with self._lock:
            for (method, path, status), count in sorted(self._requests.items()):
                labels = f'method="{method}",path="{path}",status="{status}"'
                lines.append(f"library_http_requests_total{{{labels}}} {count}")
            lines.extend([
                "# HELP library_http_request_duration_ms_sum Sum of request durations in milliseconds.",
                "# TYPE library_http_request_duration_ms_sum counter",
            ])
            for path, total in sorted(self._durations.items()):
                lines.append(f'library_http_request_duration_ms_sum{{path="{path}"}} {total:.2f}')
        return "\n".join(lines) + "\n"

