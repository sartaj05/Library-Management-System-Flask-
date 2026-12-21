"""Structured request logging and correlation IDs."""

import json
import logging
import os
import sys
import time
from uuid import uuid4

from flask import g, request


class JsonFormatter(logging.Formatter):
    def format(self, record):
        payload = {
            "timestamp": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for name in ("request_id", "method", "path", "status", "duration_ms", "remote_addr"):
            if hasattr(record, name):
                payload[name] = getattr(record, name)
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(app):
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    app.logger.handlers.clear()
    app.logger.addHandler(handler)
    app.logger.setLevel(os.environ.get("LIBRARY_LOG_LEVEL", "INFO").upper())
    app.logger.propagate = False


def register_request_logging(app):
    configure_logging(app)

    @app.before_request
    def assign_request_id():
        incoming = request.headers.get("X-Request-ID", "")
        g.request_id = incoming[:64] if incoming.isascii() and incoming.strip() else uuid4().hex
        g.request_started = time.perf_counter()

    @app.after_request
    def log_request(response):
        duration = (time.perf_counter() - getattr(g, "request_started", time.perf_counter())) * 1000
        response.headers["X-Request-ID"] = getattr(g, "request_id", uuid4().hex)
        app.logger.info(
            "http_request",
            extra={
                "request_id": response.headers["X-Request-ID"],
                "method": request.method,
                "path": request.path,
                "status": response.status_code,
                "duration_ms": round(duration, 2),
                "remote_addr": request.remote_addr,
            },
        )
        app.extensions["library_metrics"].observe_request(
            request.method, request.path, response.status_code, duration
        )
        return response
