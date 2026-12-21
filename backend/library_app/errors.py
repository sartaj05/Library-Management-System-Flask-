"""Application-wide error handling."""

from flask import g, jsonify, render_template, request
from werkzeug.exceptions import HTTPException


def wants_json():
    return request.is_json or request.path.startswith("/api/") or request.accept_mimetypes.best == "application/json"


def _payload(code, message):
    payload = {"error": message, "status": code}
    if getattr(g, "request_id", None):
        payload["request_id"] = g.request_id
    return payload


def handle_http_error(error):
    code = error.code or 500
    message = error.description or "Request failed."
    if wants_json():
        return jsonify(_payload(code, message)), code
    return render_template("error.html", code=code, message=message), code


def handle_unexpected_error(error):
    from flask import current_app
    from contextlib import closing
    from .database import connect_db
    from .services.alerts import record_alert

    current_app.logger.exception("Unhandled application error", exc_info=error)
    try:
        with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
            record_alert(conn, "unhandled_exception", "critical", "Unhandled application error", {
                "request_id": getattr(g, "request_id", ""), "path": request.path, "exception": type(error).__name__,
            })
    except Exception:
        current_app.logger.exception("Could not persist production alert")
    code = 500
    message = "The server could not complete the request."
    if wants_json():
        return jsonify(_payload(code, message)), code
    return render_template("error.html", code=code, message=message), code


def register_error_handlers(app):
    app.register_error_handler(HTTPException, handle_http_error)
    app.register_error_handler(Exception, handle_unexpected_error)
