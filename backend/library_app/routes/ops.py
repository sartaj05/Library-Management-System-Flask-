"""Liveness, readiness, and metrics endpoints for deployment probes."""

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from flask import Blueprint, current_app, jsonify, make_response, render_template, request

from ..database import MIGRATIONS, connect_db
from ..repositories.library import schema_version
from ..queue import queue_status
from ..services.preflight import run_preflight
from .backup import backup_directory, list_backups
from .staff import admin_required

ops = Blueprint("ops", __name__)


def _database_ready():
    try:
        with closing(connect_db(current_app.config["DATABASE"])) as conn:
            return schema_version(conn) == len(MIGRATIONS)
    except (OSError, sqlite3.Error):
        return False


@ops.get("/livez")
def livez():
    return jsonify(status="alive"), 200


@ops.get("/readyz")
def readyz():
    if not _database_ready():
        return jsonify(status="not_ready", database="unavailable"), 503
    return jsonify(status="ready", database="ready"), 200


@ops.get("/metrics")
def metrics():
    registry = current_app.extensions["library_metrics"]
    response = make_response(registry.prometheus())
    response.mimetype = "text/plain"
    return response


@ops.get("/queuez")
def queuez():
    return jsonify(queue=queue_status()), 200


@ops.get("/preflight")
def preflight():
    result = run_preflight(current_app.config)
    return jsonify(result), 200 if result["status"] == "ready" else 503


@ops.get("/staff/system-health")
@admin_required
def system_health():
    preflight_result = run_preflight(current_app.config)
    try:
        with closing(connect_db(current_app.config["DATABASE"])) as conn:
            schema = schema_version(conn)
            db_check = conn.execute("SELECT 1").fetchone() is not None
    except (OSError, sqlite3.Error):
        schema = None
        db_check = False
    backups = list_backups(backup_directory())
    latest = backups[0] if backups else None
    age_hours = None
    if latest:
        age_hours = round((datetime.now(timezone.utc) - latest["modified"]).total_seconds() / 3600, 1)
    return render_template(
        "system-health.html", preflight=preflight_result, schema=schema,
        migration_count=len(MIGRATIONS), db_check=db_check, queue=queue_status(),
        backup_count=len(backups), latest_backup=latest, backup_age_hours=age_hours,
    )


@ops.get("/staff/api-rate-limits")
@admin_required
def api_rate_limits():
    registry = current_app.extensions["api_rate_limiter"]
    buckets = registry.snapshot()
    payload = {
        "limit": registry.limit,
        "window_seconds": registry.window_seconds,
        "buckets": buckets,
        "allowed": sum(item["allowed"] for item in buckets),
        "blocked": sum(item["blocked"] for item in buckets),
    }
    if request.args.get("format") == "json":
        return jsonify(payload)
    return render_template("api-rate-limits.html", **payload)

