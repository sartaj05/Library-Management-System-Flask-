"""Versioned JSON API resources."""

from contextlib import closing

from flask import Blueprint, current_app, jsonify

from ..database import connect_db
from ..repositories.library import borrowing_history, library_stats, list_books

api_v1 = Blueprint("api_v1", __name__, url_prefix="/api/v1")


def _connection():
    return connect_db(current_app.config["DATABASE"])


@api_v1.get("/catalog")
def catalog():
    with closing(_connection()) as conn:
        books = list_books(conn)
    return jsonify({"version": "v1", "items": [dict(book) for book in books]})


@api_v1.get("/books")
def books():
    with closing(_connection()) as conn:
        rows = conn.execute(
            "SELECT book_id, title, author, isbn, subject, available_copies FROM books ORDER BY title COLLATE NOCASE"
        ).fetchall()
    return jsonify({"version": "v1", "items": [dict(row) for row in rows]})


@api_v1.get("/members")
def members():
    with closing(_connection()) as conn:
        rows = conn.execute(
            """SELECT member_id, name, email, member_type, institution_id, class_name,
                      section, department, expires_on, active FROM members ORDER BY name COLLATE NOCASE"""
        ).fetchall()
    return jsonify({"version": "v1", "items": [dict(row) for row in rows]})


@api_v1.get("/history")
def history():
    with closing(_connection()) as conn:
        rows = borrowing_history(conn)
    return jsonify({"version": "v1", "items": [dict(row) for row in rows]})


@api_v1.get("/stats")
def stats():
    with closing(_connection()) as conn:
        payload = library_stats(conn)
    return jsonify({"version": "v1", **payload})

