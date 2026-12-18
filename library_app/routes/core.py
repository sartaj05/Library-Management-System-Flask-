"""Core pages and circulation API endpoints."""

import sqlite3
from contextlib import closing
from io import BytesIO

from flask import Blueprint, current_app, jsonify, render_template, request, send_file
from matplotlib.figure import Figure

from ..database import MIGRATIONS, connect_db
from .branching import branch_options, owning_branch
from .catalog import book_metadata, insert_copy
from .circulation import CirculationError, available_copy, check_in, check_out
from .labels import scanned_id
from .reservations import refresh_title

core = Blueprint("core", __name__)


def get_db_connection():
    return connect_db(current_app.config["DATABASE"])


@core.route("/index")
def index():
    return render_template("index.html")


@core.route("/addBook")
def addbook():
    with closing(get_db_connection()) as conn:
        return render_template("add-book.html", branches=branch_options(conn))


@core.route("/register")
def register():
    return render_template("register-member.html")


@core.route("/borrow")
def borrow():
    return render_template("borrow-book.html")


@core.route("/return")
def returnbook():
    return render_template("return-book.html")


@core.route("/history")
def history():
    return render_template("view-borrowing-history.html")


@core.route("/status")
def status():
    return render_template("borrowing-stats.html")


@core.post("/addbook")
def add_book():
    title = request.form.get("bookTitle", "").strip()
    author = request.form.get("bookAuthor", "").strip()
    try:
        copies = int(request.form.get("availableCopies", ""))
    except ValueError:
        return jsonify(error="Enter the number of copies."), 400
    try:
        isbn, subject = book_metadata(request.form.get("isbn", ""), request.form.get("subject", ""))
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    if not title or not author or not 0 <= copies <= 1000:
        return jsonify(error="Enter a title, author, and a copy count between 0 and 1000."), 400

    with closing(get_db_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            branch_id = owning_branch(conn, request.form.get("branch_id"))
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        if conn.execute("SELECT 1 FROM books WHERE title = ? COLLATE NOCASE AND author = ? COLLATE NOCASE", (title, author)).fetchone():
            return jsonify(error="This title and author are already in the catalog."), 409
        book_id = conn.execute(
            "INSERT INTO books (title, author, available_copies, isbn, subject) VALUES (?, ?, ?, ?, ?)",
            (title, author, copies, isbn, subject),
        ).lastrowid
        for number in range(1, copies + 1):
            initial = f"BOOK-{book_id}-{number:03d}"
            accession = initial
            suffix = 1
            while conn.execute("SELECT 1 FROM book_copies WHERE accession = ?", (accession,)).fetchone():
                accession = f"{initial}-{suffix}"
                suffix += 1
            insert_copy(conn, book_id, accession, "", branch_id)
    return jsonify(message="Book added successfully"), 200


@core.get("/books")
def get_books():
    with closing(get_db_connection()) as conn:
        books = conn.execute("""
            SELECT b.book_id AS id, b.title, b.author,
                   COUNT(CASE WHEN c.status = 'available' AND r.reservation_id IS NULL AND t.transfer_id IS NULL THEN 1 END) AS availableCopies,
                   COUNT(CASE WHEN c.status <> 'withdrawn' THEN 1 END) AS totalCopies
            FROM books b LEFT JOIN book_copies c ON c.book_id = b.book_id
            LEFT JOIN reservations r ON r.copy_id = c.copy_id AND r.status = 'ready' AND r.expires_at > CURRENT_TIMESTAMP
            LEFT JOIN copy_transfers t ON t.copy_id = c.copy_id AND t.state = 'in_transit'
            GROUP BY b.book_id ORDER BY b.title, b.author
        """).fetchall()
    return jsonify([dict(book) for book in books])


@core.delete("/removebook/<int:book_id>")
def remove_book(book_id):
    with closing(get_db_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("""
            SELECT 1 FROM book_copies c LEFT JOIN copy_transfers t ON t.copy_id = c.copy_id AND t.state = 'in_transit'
            WHERE c.book_id = ? AND (c.status = 'loaned' OR t.transfer_id IS NOT NULL)
        """, (book_id,)).fetchone():
            return jsonify(error="Finish loans and transfers before withdrawing this title."), 409
        conn.execute("UPDATE book_copies SET status = 'withdrawn' WHERE book_id = ?", (book_id,))
        refresh_title(conn, book_id)
    return jsonify(message="Copies withdrawn.")


@core.post("/borrow")
def borrow_book():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(message="Enter a member ID and accession number."), 400
    member_id = data.get("member_id")
    if "member_label" in data:
        member_id = scanned_id("member", data["member_label"])
        if member_id is None:
            return jsonify(message="Scan a valid library member card."), 400
    copy_id = scanned_id("copy", data.get("copy_label"))
    if "copy_label" in data and copy_id is None:
        return jsonify(message="Scan a valid library copy label."), 400
    institution_id = data.get("institution_id", "")
    accession = data.get("accession", "")
    book_id = data.get("book_id")
    if (not isinstance(institution_id, str) or not isinstance(accession, str)
            or not institution_id.strip() and not str(member_id).isdigit()):
        return jsonify(message="Enter a valid member ID and accession number."), 400

    with closing(get_db_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        member_query = "SELECT * FROM members WHERE "
        if institution_id.strip():
            member = conn.execute(member_query + "institution_id = ?", (institution_id.strip(),)).fetchone()
        else:
            member = conn.execute(member_query + "member_id = ?", (str(member_id),)).fetchone()
        if member is None:
            return jsonify(message="Member ID not found."), 404
        if copy_id is not None:
            copy = conn.execute("SELECT * FROM book_copies WHERE copy_id = ?", (copy_id,)).fetchone()
        elif accession.strip():
            copy = conn.execute(
                "SELECT * FROM book_copies WHERE accession = ?", (accession.strip(),)
            ).fetchone()
        elif str(book_id).isdigit():
            copy = available_copy(conn, str(book_id), member["member_id"])
        else:
            return jsonify(message="Enter a copy accession number."), 400
        try:
            result = check_out(conn, member, copy)
        except CirculationError as exc:
            return jsonify(message=str(exc)), 409
    return jsonify(message="Book borrowed successfully.", **result), 201


@core.post("/return")
def return_book():
    data = request.get_json(silent=True)
    reference = data.get("borrow_id") if isinstance(data, dict) else None
    accession = data.get("accession") if isinstance(data, dict) else None
    copy_id = scanned_id("copy", data.get("copy_label")) if isinstance(data, dict) else None
    if copy_id is None and not str(reference).isdigit() and not (isinstance(accession, str) and accession.strip()):
        return jsonify(message="Enter a loan ID or copy accession number."), 400

    with closing(get_db_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        open_loan = "SELECT l.* FROM borrowing l WHERE l.return_date IS NULL AND l.voided_at IS NULL"
        if copy_id is not None:
            loan = conn.execute(open_loan + " AND l.copy_id = ?", (copy_id,)).fetchone()
        elif isinstance(accession, str) and accession.strip():
            loan = conn.execute(
                open_loan + " AND l.copy_id = (SELECT copy_id FROM book_copies WHERE accession = ?)",
                (accession.strip(),),
            ).fetchone()
        else:
            loan = conn.execute(open_loan + " AND l.borrow_id = ?", (str(reference),)).fetchone()
        if loan is None:
            return jsonify(message="Loan not found or already returned."), 404
        result = check_in(conn, loan)
    return jsonify(message="Book returned successfully.", **result)


@core.get("/api/history")
def get_borrowing_history():
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("""
            SELECT borrow_id, member_id, book_id, borrow_date, return_date, voided_at
            FROM borrowing
            ORDER BY borrow_date DESC
        """)
        return jsonify([dict(row) for row in cursor.fetchall()]), 200
    except sqlite3.Error as exc:
        current_app.logger.exception("Database error while retrieving borrowing history", exc_info=exc)
        return jsonify({"message": "Error retrieving borrowing history"}), 500
    finally:
        conn.close()


@core.get("/borrow-history")
def borrow_history():
    with closing(get_db_connection()) as conn:
        records = conn.execute("""
            SELECT borrowing.*, book_copies.accession FROM borrowing
            LEFT JOIN book_copies USING (copy_id)
            WHERE borrowing.return_date IS NULL AND borrowing.voided_at IS NULL
            ORDER BY borrow_id DESC
        """).fetchall()
    return jsonify([dict(borrow) for borrow in records])


@core.get("/api/borrowing-stats")
def borrowing_stats():
    with closing(get_db_connection()) as conn:
        stats = conn.execute("""
            SELECT strftime('%Y-%m', borrow_date) AS borrow_month, COUNT(*) AS borrow_count
            FROM borrowing
            WHERE voided_at IS NULL
            GROUP BY borrow_month
            ORDER BY borrow_month
        """).fetchall()
    return jsonify({
        "months": [row["borrow_month"] for row in stats],
        "counts": [row["borrow_count"] for row in stats],
    })


@core.get("/generate_chart")
def generate_chart():
    with closing(get_db_connection()) as conn:
        counts = conn.execute("""
            SELECT strftime('%Y-%m', borrow_date) AS month, COUNT(*) AS count
            FROM borrowing WHERE voided_at IS NULL GROUP BY month ORDER BY month
        """).fetchall()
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
            version = conn.execute("PRAGMA user_version").fetchone()[0]
        return ("", 204) if version == len(MIGRATIONS) else ("Database is not ready.", 503)
    except sqlite3.Error:
        return "Database is not ready.", 503


@core.get("/api/borrowing-history")
def borrowing_history():
    with closing(get_db_connection()) as conn:
        history = conn.execute("""
            SELECT borrow_id, member_id, book_id, borrow_date, return_date, voided_at
            FROM borrowing
            ORDER BY borrow_date DESC
        """).fetchall()
    return jsonify([dict(row) for row in history])


@core.get("/api/stats")
def get_stats():
    conn = get_db_connection()
    try:
        stats = {
            "total_books": conn.execute("SELECT COUNT(*) AS count FROM books").fetchone()["count"],
            "total_members": conn.execute("SELECT COUNT(*) AS count FROM members").fetchone()["count"],
            "borrowed_books": conn.execute(
                "SELECT COUNT(*) AS count FROM borrowing WHERE return_date IS NULL AND voided_at IS NULL"
            ).fetchone()["count"],
            "returned_books": conn.execute(
                "SELECT COUNT(*) AS count FROM borrowing WHERE return_date IS NOT NULL"
            ).fetchone()["count"],
        }
        return jsonify(stats), 200
    except sqlite3.Error:
        current_app.logger.exception("Database error while fetching library stats")
        return jsonify({"error": "Failed to fetch stats"}), 500
    finally:
        conn.close()


@core.get("/feehistory")
def get_feehistory():
    with closing(get_db_connection()) as conn:
        fees = conn.execute("""
            SELECT f.*, charge_cents / 100.0 AS fees, waived_at IS NOT NULL AS waived
            FROM fine_balances f ORDER BY f.date DESC
        """).fetchall()
    return jsonify([dict(row) for row in fees]), 200
