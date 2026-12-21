"""Liveness, readiness, and metrics endpoints for deployment probes."""

import sqlite3
from contextlib import closing

from flask import Blueprint, current_app, jsonify, make_response

from ..database import MIGRATIONS, connect_db
from ..repositories.library import schema_version
from ..queue import queue_status
from ..services.preflight import run_preflight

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

