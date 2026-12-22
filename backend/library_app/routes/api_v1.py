"""Versioned JSON API resources."""

from contextlib import closing
from functools import wraps

from flask import Blueprint, current_app, g, jsonify, request

from ..database import connect_db
from ..repositories.library import borrowing_history, library_stats, list_books
from ..services.api_keys import authenticate_api_key

api_v1 = Blueprint("api_v1", __name__, url_prefix="/api/v1")


def _connection():
    return connect_db(current_app.config["DATABASE"])


def api_key_required(scope):
    def decorate(view):
        @wraps(view)
        def checked(*args, **kwargs):
            raw_key = request.headers.get("X-API-Key", "")
            if not raw_key:
                authorization = request.headers.get("Authorization", "")
                if authorization.lower().startswith("bearer "):
                    raw_key = authorization[7:].strip()
            with closing(_connection()) as conn, conn:
                principal, error = authenticate_api_key(conn, raw_key, scope)
            rate_limiter = current_app.extensions["api_rate_limiter"]
            rate_key = f"api-key:{principal['api_key_id']}" if principal else f"ip:{request.remote_addr or 'unknown'}"
            if not rate_limiter.allow(rate_key):
                response = jsonify(error="API rate limit exceeded. Try again later.")
                response.headers["Retry-After"] = str(rate_limiter.retry_after(rate_key))
                return response, 429
            if error:
                status = 403 if error == "scope" else 401
                response = jsonify(error="This API key does not have the required scope." if error == "scope" else "A valid API key is required.")
                if status == 401:
                    response.headers["WWW-Authenticate"] = "Bearer"
                return response, status
            g.api_key = principal
            return view(*args, **kwargs)
        return checked
    return decorate


@api_v1.get("/catalog")
def catalog():
    with closing(_connection()) as conn:
        books = list_books(conn)
    return jsonify({"version": "v1", "items": [dict(book) for book in books]})


@api_v1.get("/books")
@api_key_required("catalog:read")
def books():
    with closing(_connection()) as conn:
        rows = conn.execute(
            "SELECT book_id, title, author, isbn, subject, available_copies FROM books ORDER BY title COLLATE NOCASE"
        ).fetchall()
    return jsonify({"version": "v1", "items": [dict(row) for row in rows]})


@api_v1.get("/members")
@api_key_required("members:read")
def members():
    with closing(_connection()) as conn:
        rows = conn.execute(
            """SELECT member_id, name, email, member_type, institution_id, class_name,
                      section, department, expires_on, active FROM members ORDER BY name COLLATE NOCASE"""
        ).fetchall()
    return jsonify({"version": "v1", "items": [dict(row) for row in rows]})


@api_v1.get("/history")
@api_key_required("history:read")
def history():
    with closing(_connection()) as conn:
        rows = borrowing_history(conn)
    return jsonify({"version": "v1", "items": [dict(row) for row in rows]})


@api_v1.get("/stats")
@api_key_required("stats:read")
def stats():
    with closing(_connection()) as conn:
        payload = library_stats(conn)
    return jsonify({"version": "v1", **payload})

