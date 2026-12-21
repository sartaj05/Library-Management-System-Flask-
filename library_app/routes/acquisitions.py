import sqlite3
from contextlib import closing

from flask import Blueprint, abort, current_app, g, redirect, render_template, request, url_for

from .audit import reason_from_form, staff_event
from .branching import branch_options, owning_branch
from .catalog import book_metadata, insert_copy
from ..database import connect_db
from ..services.authority_records import resolve_authority
from .finance import money_cents
from .reservations import refresh_title
from .staff import admin_required

acquisitions = Blueprint("acquisitions", __name__)

SUMMARY = """
    SELECT a.*, s.kind, s.name AS source,
           COALESCE(SUM(r.quantity), 0) AS received_qty,
           COALESCE(SUM(r.quantity * r.unit_cents), 0) AS total_cents
    FROM acquisitions a JOIN acquisition_sources s USING (source_id)
    LEFT JOIN acquisition_receipts r USING (acquisition_id)
"""


@acquisitions.route("/acquisitions", methods=("GET", "POST"))
def overview():
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        if request.method == "POST":
            title = request.form.get("title", "").strip()
            author = request.form.get("author", "").strip()
            note = request.form.get("note", "").strip()
            source = conn.execute(
                "SELECT * FROM acquisition_sources WHERE source_id = ?", (request.form.get("source_id"),)
            ).fetchone()
            if not source or not 1 <= len(title) <= 254 or not 1 <= len(author) <= 254 or len(note) > 500:
                abort(400, "Enter a title, author, and supplier or donor.")
            try:
                quantity = int(request.form.get("quantity", ""))
                isbn, subject = book_metadata(request.form.get("isbn", ""), request.form.get("subject", ""))
                cents = money_cents(request.form.get("estimated_cost", "0").strip() or "0")
                if not 1 <= quantity <= 500 or (source["kind"] == "donation" and cents):
                    raise ValueError("Enter a quantity from 1 to 500. Donations carry no purchase cost.")
            except ValueError as exc:
                abort(400, str(exc))
            with conn:
                acquisition_id = conn.execute("""
                    INSERT INTO acquisitions (source_id, title, author, isbn, subject, requested_qty,
                                              estimated_unit_cents, note, requested_by)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (source["source_id"], title, author, isbn, subject, quantity, cents, note, g.staff["user_id"])).lastrowid
                staff_event(conn, "Acquisition requested", "acquisition", acquisition_id, note or source["kind"])
            return redirect(url_for("acquisitions.details", acquisition_id=acquisition_id))
        rows = conn.execute(SUMMARY + " GROUP BY a.acquisition_id ORDER BY a.acquisition_id DESC").fetchall()
        sources = conn.execute("SELECT * FROM acquisition_sources ORDER BY kind, name").fetchall()
    return render_template("acquisitions.html", items=rows, sources=sources)


@acquisitions.post("/acquisitions/sources")
def add_source():
    kind = request.form.get("kind")
    name = request.form.get("name", "").strip()
    contact = request.form.get("contact", "").strip()
    if kind not in ("purchase", "donation") or not 1 <= len(name) <= 120 or len(contact) > 254:
        abort(400, "Enter a valid supplier or donor.")
    try:
        with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
            conn.execute("INSERT INTO acquisition_sources (kind, name, contact) VALUES (?, ?, ?)", (kind, name, contact))
    except sqlite3.IntegrityError:
        abort(409, "This supplier or donor is already registered.")
    return redirect(url_for("acquisitions.overview"))


def request_record(conn, acquisition_id):
    row = conn.execute(SUMMARY + " WHERE a.acquisition_id = ? GROUP BY a.acquisition_id", (acquisition_id,)).fetchone()
    if row is None:
        abort(404)
    return row


@acquisitions.get("/acquisitions/<int:acquisition_id>")
def details(acquisition_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        item = request_record(conn, acquisition_id)
        locations = branch_options(conn)
        receipts = conn.execute("""
            SELECT r.*, u.username, GROUP_CONCAT(c.accession, ', ') AS accessions
            FROM acquisition_receipts r JOIN users u ON u.user_id = r.received_by
            LEFT JOIN book_copies c ON c.acquisition_receipt_id = r.receipt_id
            WHERE r.acquisition_id = ? GROUP BY r.receipt_id ORDER BY r.receipt_id DESC
        """, (acquisition_id,)).fetchall()
    return render_template("acquisition.html", item=item, receipts=receipts, branches=locations)


def find_book(conn, item):
    if item["book_id"]:
        return item["book_id"]
    matches = conn.execute("""
        SELECT book_id FROM books WHERE (? <> '' AND isbn = ?) OR (
            title = ? COLLATE NOCASE AND author = ? COLLATE NOCASE AND (? = '' OR isbn IN ('', ?))
        )
    """, (item["isbn"], item["isbn"], item["title"], item["author"], item["isbn"], item["isbn"])).fetchall()
    if len(matches) > 1:
        raise ValueError("More than one catalog record matches. Resolve the duplicate records first.")
    if matches:
        book_id = matches[0]["book_id"]
        conn.execute("""
            UPDATE books SET isbn = COALESCE(NULLIF(isbn, ''), ?), subject = COALESCE(NULLIF(subject, ''), ?)
            WHERE book_id = ?
        """, (item["isbn"], item["subject"], book_id))
        return book_id
    book_id = conn.execute("""
        INSERT INTO books (title, author, available_copies, isbn, subject) VALUES (?, ?, 0, ?, ?)
    """, (item["title"], item["author"], item["isbn"], item["subject"])).lastrowid
    author_id, author = resolve_authority(conn, "author", None, item["author"])
    subject_id, subject = resolve_authority(conn, "subject", None, item["subject"])
    conn.execute(
        """UPDATE books SET author = ?, subject = ?, author_authority_id = ?, subject_authority_id = ?
           WHERE book_id = ?""", (author, subject, author_id, subject_id, book_id)
    )
    return book_id


@acquisitions.post("/acquisitions/<int:acquisition_id>/receive")
def receive(acquisition_id):
    accessions = [value.strip() for value in request.form.get("accessions", "").splitlines() if value.strip()]
    shelf = request.form.get("shelf", "")
    try:
        with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            item = request_record(conn, acquisition_id)
            if item["cancelled_at"] or not 1 <= len(accessions) <= item["requested_qty"] - item["received_qty"]:
                abort(409, "Enter one accession per copy, within the remaining quantity.")
            cost = money_cents(request.form.get("unit_cost", "").strip() or "0")
            if item["kind"] == "donation" and cost:
                raise ValueError("Donation receipts cannot include a purchase cost.")
            branch_id = owning_branch(conn, request.form.get('branch_id'))
            book_id = find_book(conn, item)
            receipt_id = conn.execute("""
                INSERT INTO acquisition_receipts (acquisition_id, quantity, unit_cents, received_by)
                VALUES (?, ?, ?, ?)
            """, (acquisition_id, len(accessions), cost, g.staff["user_id"])).lastrowid
            for accession in accessions:
                copy_id = insert_copy(conn, book_id, accession, shelf, branch_id)
                conn.execute("UPDATE book_copies SET acquisition_receipt_id = ? WHERE copy_id = ?", (receipt_id, copy_id))
            conn.execute("UPDATE acquisitions SET book_id = ? WHERE acquisition_id = ?", (book_id, acquisition_id))
            refresh_title(conn, book_id)
            staff_event(conn, "Acquisition received", "acquisition", acquisition_id, f"{len(accessions)} copies ? batch {receipt_id}")
    except ValueError as exc:
        abort(400, str(exc))
    except sqlite3.IntegrityError:
        abort(409, "An accession number is already in use. The receipt was not recorded.")
    return redirect(url_for("acquisitions.details", acquisition_id=acquisition_id))


@acquisitions.post("/acquisitions/<int:acquisition_id>/cancel")
@admin_required
def cancel(acquisition_id):
    reason = reason_from_form()
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        item = request_record(conn, acquisition_id)
        if item["cancelled_at"] or item["received_qty"] >= item["requested_qty"]:
            abort(409, "This request has no pending quantity.")
        conn.execute("UPDATE acquisitions SET cancelled_at = CURRENT_TIMESTAMP WHERE acquisition_id = ?", (acquisition_id,))
        staff_event(conn, "Pending acquisition cancelled", "acquisition", acquisition_id, reason)
    return redirect(url_for("acquisitions.details", acquisition_id=acquisition_id))
