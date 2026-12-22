"""Core pages and circulation API endpoints."""

import sqlite3
import json
from contextlib import closing
from datetime import date, timedelta
from io import BytesIO

from flask import Blueprint, current_app, g, jsonify, render_template, request, send_file, url_for
from matplotlib.figure import Figure

from ..api.responses import success
from ..api.schemas import ValidationError, parse_book_form, parse_borrow_payload, parse_return_payload
from ..database import MIGRATIONS, connect_db
from ..services.authority_records import list_authorities
from ..services.dashboard import ensure_dashboard_widgets
from ..services.analytics import advanced_circulation_metrics
from ..repositories.library import (
    borrowing_history as fetch_borrowing_history,
    fee_history,
    library_stats,
    list_books,
    monthly_borrowing_stats,
    open_borrowing_history,
    schema_version,
)
from ..services.library import checkout_book, create_book, return_book as return_loan, withdraw_book
from ..services.webhooks import publish_event
from .branching import branch_options, owning_branch
from .catalog import book_metadata
from .circulation import CirculationError, available_copy
from .labels import scanned_id
from .staff import permission_required

core = Blueprint("core", __name__)


def get_db_connection():
    return connect_db(current_app.config["DATABASE"])


@core.get("/manifest.webmanifest")
def manifest():
    return send_file(
        current_app.static_folder + "/manifest.webmanifest",
        mimetype="application/manifest+json",
        max_age=3600,
    )


@core.get("/service-worker.js")
def service_worker():
    response = send_file(
        current_app.static_folder + "/service-worker.js",
        mimetype="application/javascript",
        max_age=0,
    )
    response.headers["Service-Worker-Allowed"] = "/"
    return response


@core.get("/offline")
def offline():
    return send_file(current_app.static_folder + "/offline.html", mimetype="text/html", max_age=0)


def _cached_circulation_response(conn, operation, client_request_id):
    if not isinstance(client_request_id, str) or not 16 <= len(client_request_id) <= 128:
        return None
    row = conn.execute(
        "SELECT response_json, status_code FROM offline_circulation_operations WHERE client_request_id = ? AND operation = ?",
        (client_request_id, operation),
    ).fetchone()
    if row is None:
        return None
    return jsonify(json.loads(row["response_json"])), row["status_code"]


def _record_circulation_response(conn, operation, client_request_id, payload, status_code):
    if isinstance(client_request_id, str) and 16 <= len(client_request_id) <= 128:
        conn.execute(
            """INSERT OR IGNORE INTO offline_circulation_operations
               (client_request_id, operation, response_json, status_code) VALUES (?, ?, ?, ?)""",
            (client_request_id, operation, json.dumps(payload, separators=(",", ":")), status_code),
        )


@core.route("/index")
def index():
    with closing(get_db_connection()) as conn, conn:
        widgets = ensure_dashboard_widgets(conn, g.staff["user_id"])
        today = date.today().isoformat()
        overdue = conn.execute(
            """SELECT COUNT(*) FROM borrowing
               WHERE return_date IS NULL AND voided_at IS NULL AND due_date < ?""", (today,)
        ).fetchone()[0]
        due_soon = conn.execute(
            """SELECT COUNT(*) FROM borrowing
               WHERE return_date IS NULL AND voided_at IS NULL
                 AND due_date >= ? AND due_date <= date(?, '+7 day')""", (today, today)
        ).fetchone()[0]
        reservation_counts = conn.execute(
            "SELECT status, COUNT(*) AS count FROM reservations GROUP BY status"
        ).fetchall()
        recent_activity = conn.execute(
            """SELECT l.borrow_id, l.borrow_date, l.due_date, l.return_date, b.title, m.name
               FROM borrowing l JOIN books b USING (book_id) JOIN members m USING (member_id)
               ORDER BY l.borrow_id DESC LIMIT 5"""
        ).fetchall()
    return render_template(
        "index.html", widgets=[dict(row) for row in widgets if row["visible"]],
        attention={"overdue": overdue, "due_soon": due_soon,
                   "reservations": {row["status"]: row["count"] for row in reservation_counts}},
        recent_activity=recent_activity,
    )


@core.get("/api/global-search")
def global_search():
    """Search staff-visible records for the command palette."""
    query = request.args.get("q", "").strip()[:80]
    if len(query) < 2:
        return jsonify(query=query, results=[])

    pattern = f"%{query}%"
    with closing(get_db_connection()) as conn:
        books = conn.execute(
            """SELECT book_id, title, author, isbn, subject
               FROM books
               WHERE title LIKE ? COLLATE NOCASE
                  OR author LIKE ? COLLATE NOCASE
                  OR isbn LIKE ? COLLATE NOCASE
                  OR subject LIKE ? COLLATE NOCASE
               ORDER BY title COLLATE NOCASE, book_id
               LIMIT 6""",
            (pattern, pattern, pattern, pattern),
        ).fetchall()
        members = conn.execute(
            """SELECT member_id, name, email, institution_id
               FROM members
               WHERE name LIKE ? COLLATE NOCASE
                  OR email LIKE ? COLLATE NOCASE
                  OR institution_id LIKE ? COLLATE NOCASE
                  OR CAST(member_id AS TEXT) LIKE ?
               ORDER BY name COLLATE NOCASE, member_id
               LIMIT 6""",
            (pattern, pattern, pattern, pattern),
        ).fetchall()

    results = [
        {
            "kind": "book",
            "title": row["title"],
            "detail": "Book · " + row["author"] + (f" · ISBN {row['isbn']}" if row["isbn"] else ""),
            "url": url_for("catalog.availability", book_id=row["book_id"]),
        }
        for row in books
    ]
    results.extend(
        {
            "kind": "member",
            "title": row["name"],
            "detail": "Member #{} · {}".format(row["member_id"], row["email"] or "No email"),
            "url": url_for("member_profiles.edit", member_id=row["member_id"]),
        }
        for row in members
    )
    return jsonify(query=query, results=results)


def dashboard_analytics_data(conn):
    """Build the small, chart-friendly dataset used by the staff dashboard."""
    today = date.today()
    due_rows = conn.execute(
        "SELECT due_date FROM borrowing WHERE return_date IS NULL AND voided_at IS NULL"
    ).fetchall()
    due_dates = [
        date.fromisoformat(str(row["due_date"])[:10])
        for row in due_rows
        if row["due_date"]
    ]
    top_titles = conn.execute("""
        SELECT b.title, COUNT(*) AS count
        FROM borrowing l JOIN books b USING (book_id)
        WHERE l.voided_at IS NULL
        GROUP BY b.book_id, b.title
        ORDER BY count DESC, b.title COLLATE NOCASE
        LIMIT 5
    """).fetchall()
    inventory = conn.execute(
        "SELECT status, COUNT(*) AS count FROM book_copies GROUP BY status ORDER BY status"
    ).fetchall()
    reservations = conn.execute(
        "SELECT status, COUNT(*) AS count FROM reservations GROUP BY status ORDER BY status"
    ).fetchall()
    monthly = monthly_borrowing_stats(conn)
    return {
        "summary": library_stats(conn),
        "due_soon": sum(today <= value <= today + timedelta(days=7) for value in due_dates),
        "overdue": sum(value < today for value in due_dates),
        "monthly_loans": {
            "labels": [row["month"] for row in monthly],
            "values": [row["count"] for row in monthly],
        },
        "top_titles": {
            "labels": [row["title"] for row in top_titles],
            "values": [row["count"] for row in top_titles],
        },
        "inventory": {
            "labels": [row["status"] for row in inventory],
            "values": [row["count"] for row in inventory],
        },
        "reservations": {row["status"]: row["count"] for row in reservations},
        "advanced": advanced_circulation_metrics(conn),
    }


@core.get("/dashboard/analytics")
@permission_required("reports")
def dashboard_analytics():
    return render_template("dashboard-analytics.html")


@core.get("/api/dashboard/analytics")
@permission_required("reports")
def dashboard_analytics_api():
    with closing(get_db_connection()) as conn:
        return jsonify(dashboard_analytics_data(conn))


@core.route("/addBook")
def addbook():
    with closing(get_db_connection()) as conn:
        return render_template(
            "add-book.html",
            branches=branch_options(conn),
            author_authorities=list_authorities(conn, "author", active_only=True),
            subject_authorities=list_authorities(conn, "subject", active_only=True),
        )


@core.route("/register")
def register():
    return render_template("register-member.html")


@core.route("/borrow")
def borrow():
    return render_template("borrow-book.html")


@core.route("/return")
def returnbook():
    return render_template("return-book.html")


@core.get("/circulation/kiosk")
@permission_required("circulation")
def circulation_kiosk():
    return render_template("circulation-kiosk.html")


@core.route("/history")
def history():
    return render_template("view-borrowing-history.html")


@core.route("/status")
def status():
    return render_template("borrowing-stats.html")


@core.post("/addbook")
def add_book():
    try:
        payload = parse_book_form(request.form, book_metadata)
    except ValidationError as exc:
        return jsonify(error=str(exc)), 400

    with closing(get_db_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            branch_id = owning_branch(conn, payload.branch_id)
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        try:
            create_book(
                conn, payload.title, payload.author, payload.copies, payload.isbn, payload.subject, branch_id,
                author_authority_id=request.form.get("author_authority_id"),
                subject_authority_id=request.form.get("subject_authority_id"),
                created_by=g.staff["user_id"],
            )
        except ValueError as exc:
            return jsonify(error=str(exc)), 409
    return success("Book added successfully")


@core.get("/books")
def get_books():
    with closing(get_db_connection()) as conn:
        books = list_books(conn)
    return jsonify([dict(book) for book in books])


@core.delete("/removebook/<int:book_id>")
def remove_book(book_id):
    with closing(get_db_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        if not withdraw_book(conn, book_id):
            return jsonify(error="Finish loans and transfers before withdrawing this title."), 409
    return jsonify(message="Copies withdrawn.")


@core.post("/borrow")
def borrow_book():
    request_data = request.get_json(silent=True)
    client_request_id = request_data.get("client_request_id") if isinstance(request_data, dict) else None
    try:
        payload = parse_borrow_payload(request_data, scanned_id)
    except ValidationError as exc:
        return jsonify(message=str(exc)), 400

    with closing(get_db_connection()) as conn, conn:
        if cached := _cached_circulation_response(conn, "borrow", client_request_id):
            return cached
        conn.execute("BEGIN IMMEDIATE")
        member_query = "SELECT * FROM members WHERE "
        if payload.institution_id:
            member = conn.execute(member_query + "institution_id = ?", (payload.institution_id,)).fetchone()
        else:
            member = conn.execute(member_query + "member_id = ?", (str(payload.member_id),)).fetchone()
        if member is None:
            return jsonify(message="Member ID not found."), 404
        if payload.copy_id is not None:
            copy = conn.execute("SELECT * FROM book_copies WHERE copy_id = ?", (payload.copy_id,)).fetchone()
        elif payload.accession:
            copy = conn.execute(
                "SELECT * FROM book_copies WHERE accession = ?", (payload.accession,)
            ).fetchone()
        elif str(payload.book_id).isdigit():
            copy = available_copy(conn, str(payload.book_id), member["member_id"])
        else:
            return jsonify(message="Enter a copy accession number."), 400
        try:
            result = checkout_book(conn, member, copy)
        except CirculationError as exc:
            return jsonify(message=str(exc)), 409
        publish_event(conn, "loan.checked_out", {"borrow_id": result["borrow_id"], "member_id": member["member_id"], "book_id": copy["book_id"], "accession": result["accession"], "due_date": result["due_date"]})
        response_payload = {"message": "Book borrowed successfully.", **result}
        _record_circulation_response(conn, "borrow", client_request_id, response_payload, 201)
    return jsonify(response_payload), 201


@core.post("/return")
def return_book():
    request_data = request.get_json(silent=True)
    client_request_id = request_data.get("client_request_id") if isinstance(request_data, dict) else None
    try:
        payload = parse_return_payload(request_data, scanned_id)
    except ValidationError as exc:
        return jsonify(message=str(exc)), 400

    with closing(get_db_connection()) as conn, conn:
        if cached := _cached_circulation_response(conn, "return", client_request_id):
            return cached
        conn.execute("BEGIN IMMEDIATE")
        open_loan = "SELECT l.* FROM borrowing l WHERE l.return_date IS NULL AND l.voided_at IS NULL"
        if payload.copy_id is not None:
            loan = conn.execute(open_loan + " AND l.copy_id = ?", (payload.copy_id,)).fetchone()
        elif payload.accession:
            loan = conn.execute(
                open_loan + " AND l.copy_id = (SELECT copy_id FROM book_copies WHERE accession = ?)",
                (payload.accession,),
            ).fetchone()
        else:
            loan = conn.execute(open_loan + " AND l.borrow_id = ?", (str(payload.reference),)).fetchone()
        if loan is None:
            return jsonify(message="Loan not found or already returned."), 404
        result = return_loan(conn, loan)
        publish_event(conn, "loan.returned", {"borrow_id": loan["borrow_id"], "member_id": loan["member_id"], "book_id": loan["book_id"], "return_date": result["return_date"], "late_fee": result["late_fee"]})
        response_payload = {"message": "Book returned successfully.", **result}
        _record_circulation_response(conn, "return", client_request_id, response_payload, 200)
    return jsonify(response_payload), 200


@core.get("/api/history")
def get_borrowing_history():
    conn = get_db_connection()
    try:
        return jsonify([dict(row) for row in fetch_borrowing_history(conn)]), 200
    except sqlite3.Error as exc:
        current_app.logger.exception("Database error while retrieving borrowing history", exc_info=exc)
        return jsonify({"message": "Error retrieving borrowing history"}), 500
    finally:
        conn.close()


@core.get("/borrow-history")
def borrow_history():
    with closing(get_db_connection()) as conn:
        records = open_borrowing_history(conn)
    return jsonify([dict(borrow) for borrow in records])


@core.get("/api/borrowing-stats")
def borrowing_stats():
    with closing(get_db_connection()) as conn:
        stats = monthly_borrowing_stats(conn)
    return jsonify({
        "months": [row["month"] for row in stats],
        "counts": [row["count"] for row in stats],
    })


@core.get("/generate_chart")
def generate_chart():
    with closing(get_db_connection()) as conn:
        counts = monthly_borrowing_stats(conn)
    figure = Figure(figsize=(8, 4), layout="tight")
    chart = figure.subplots()
    chart.bar([row["month"] for row in counts], [row["count"] for row in counts], color="steelblue")
    chart.set(title="Books borrowed by month", xlabel="Month", ylabel="Loans")
    chart.tick_params(axis="x", labelrotation=45)
    output = BytesIO()
    figure.savefig(output, format="png")
    output.seek(0)
    return send_file(output, mimetype="image/png")


@core.get("/healthz")
def health():
    try:
        with closing(get_db_connection()) as conn:
            version = schema_version(conn)
        return ("", 204) if version == len(MIGRATIONS) else ("Database is not ready.", 503)
    except sqlite3.Error:
        return "Database is not ready.", 503


@core.get("/api/borrowing-history")
def borrowing_history():
    with closing(get_db_connection()) as conn:
        history = fetch_borrowing_history(conn)
    return jsonify([dict(row) for row in history])


@core.get("/api/stats")
def get_stats():
    conn = get_db_connection()
    try:
        stats = library_stats(conn)
        return jsonify(stats), 200
    except sqlite3.Error:
        current_app.logger.exception("Database error while fetching library stats")
        return jsonify({"error": "Failed to fetch stats"}), 500
    finally:
        conn.close()


@core.get("/feehistory")
def get_feehistory():
    with closing(get_db_connection()) as conn:
        fees = fee_history(conn)
    return jsonify([dict(row) for row in fees]), 200
