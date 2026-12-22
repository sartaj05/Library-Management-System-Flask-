import re
import sqlite3
from contextlib import closing
from urllib.parse import urlparse

from flask import Blueprint, abort, current_app, g, jsonify, redirect, render_template, request, session, url_for

from .branching import branch_options, owning_branch, transfer_pending
from ..services.branch_access import can_access_branch
from ..database import connect_db
from ..services.book_metadata import MetadataLookupError, lookup_isbn
from ..services.catalog_duplicates import CatalogMergeError, find_duplicate_groups, merge_catalog_records
from .audit import reason_from_form, staff_event
from .reservations import refresh_title
from .staff import admin_required

catalog = Blueprint("catalog", __name__)
CATALOG_PAGE_SIZE = 25
SORT_OPTIONS = {
    "title": "b.title COLLATE NOCASE, b.author COLLATE NOCASE, b.book_id",
    "author": "b.author COLLATE NOCASE, b.title COLLATE NOCASE, b.book_id",
    "availability": "available DESC, b.title COLLATE NOCASE, b.book_id",
}


@catalog.get("/catalog/duplicates")
@admin_required
def duplicates():
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        groups = find_duplicate_groups(conn)
    return render_template("catalog-duplicates.html", groups=groups)


@catalog.post("/catalog/duplicates/<int:source_id>/merge/<int:target_id>")
@admin_required
def merge_duplicates(source_id, target_id):
    reason = reason_from_form()
    try:
        with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            copies_moved = merge_catalog_records(conn, source_id, target_id, g.staff["user_id"], reason)
            refresh_title(conn, target_id)
            staff_event(
                conn, "Catalog records merged", "catalog", target_id,
                f"{reason} ({copies_moved} copies moved)",
            )
    except CatalogMergeError as exc:
        abort(409, str(exc))
    except sqlite3.IntegrityError:
        abort(409, "The records have conflicting active circulation data and were not merged.")
    return redirect(url_for("catalog.duplicates"))


def insert_copy(conn, book_id, accession, shelf, branch_id=1):
    accession = accession.strip().upper()
    shelf = shelf.strip()
    if not 1 <= len(accession) <= 64 or not all(character.isprintable() for character in accession):
        raise ValueError("Enter an accession number of 1 to 64 characters.")
    if len(shelf) > 80:
        raise ValueError("Shelf location must contain at most 80 characters.")
    return conn.execute(
        "INSERT INTO book_copies (book_id, accession, shelf, branch_id) VALUES (?, ?, ?, ?)",
        (book_id, accession, shelf, branch_id),
    ).lastrowid


@catalog.route("/books/<int:book_id>/copies", methods=("GET", "POST"))
def copies(book_id):
    error = None
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        book = conn.execute("""
            SELECT b.book_id, b.title, b.author, b.isbn, b.subject, b.cover_url, b.metadata_source, b.metadata_checked_at,
                   d.digital_id, d.format AS digital_format, d.resource_url, d.active AS digital_active
            FROM books b LEFT JOIN digital_editions d USING (book_id)
            WHERE b.book_id = ?
        """, (book_id,)).fetchone()
        if book is None:
            abort(404)
        if request.method == "POST":
            try:
                with conn:
                    branch_id = owning_branch(conn, request.form.get("branch_id"))
                    insert_copy(conn, book_id, request.form.get("accession", ""), request.form.get("shelf", ""), branch_id)
                    refresh_title(conn, book_id)
            except ValueError as exc:
                error = str(exc)
            except sqlite3.IntegrityError:
                error = "That accession number is already in use."
            else:
                return redirect(url_for("catalog.copies", book_id=book_id))
        inventory = conn.execute(
            """
            SELECT c.*, br.name AS branch, t.transfer_id FROM book_copies c JOIN branches br USING (branch_id)
            LEFT JOIN copy_transfers t ON t.copy_id = c.copy_id AND t.state = 'in_transit'
            WHERE c.book_id = ? ORDER BY accession
            """, (book_id,)
        ).fetchall()
        locations = branch_options(conn)
    return render_template("copies.html", book=book, copies=inventory, error=error, branches=locations), 400 if error else 200


@catalog.post("/copies/<int:copy_id>/shelf")
def move_copy(copy_id):
    shelf = request.form.get("shelf", "").strip()
    if len(shelf) > 80:
        abort(400, "Shelf location must contain at most 80 characters.")
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        copy = conn.execute("SELECT book_id, branch_id FROM book_copies WHERE copy_id = ?", (copy_id,)).fetchone()
        if copy is None:
            abort(404)
        if not can_access_branch(conn, g.staff["user_id"] if g.staff else None, copy["branch_id"], "edit"):
            abort(403)
        if transfer_pending(conn, copy_id):
            abort(409, "Finish the transfer before moving this copy.")
        copy = conn.execute(
            "UPDATE book_copies SET shelf = ? WHERE copy_id = ?", (shelf, copy_id)
        )
        if not copy.rowcount:
            abort(404)
        book_id = conn.execute("SELECT book_id FROM book_copies WHERE copy_id = ?", (copy_id,)).fetchone()[0]
    return redirect(url_for("catalog.copies", book_id=book_id))


@catalog.post("/copies/<int:copy_id>/withdraw")
@admin_required
def withdraw_copy(copy_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        if transfer_pending(conn, copy_id):
            abort(409, "Finish the transfer before withdrawing this copy.")
        copy = conn.execute(
            "UPDATE book_copies SET status = 'withdrawn' WHERE copy_id = ? AND status = 'available'", (copy_id,)
        )
        if not copy.rowcount:
            abort(409, "Only available copies can be withdrawn.")
        book_id = conn.execute("SELECT book_id FROM book_copies WHERE copy_id = ?", (copy_id,)).fetchone()[0]
        refresh_title(conn, book_id)
    return redirect(url_for("catalog.copies", book_id=book_id))


def book_metadata(isbn, subject):
    isbn = re.sub(r"[\s-]+", "", isbn.strip().upper())
    subject = subject.strip()
    if isbn and not re.fullmatch(r"(?:[0-9]{9}[0-9X]|[0-9]{13})", isbn):
        raise ValueError("Enter a 10- or 13-character ISBN.")
    if len(subject) > 120:
        raise ValueError("Enter a subject of at most 120 characters.")
    return isbn, subject


@catalog.get("/catalog")
def search():
    query = request.args.get("q", "").strip()[:160]
    author = request.args.get("author", "").strip()[:80]
    subject = request.args.get("subject", "").strip()[:120]
    availability = request.args.get("availability", "all")
    sort = request.args.get("sort", "title")
    page = request.args.get("page", 1, type=int)
    if not 1 <= page <= 100000 or availability not in ("all", "available", "unavailable") or sort not in SORT_OPTIONS:
        abort(400)
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        selected = request.args.get("branch_id", type=int)
        if selected is not None:
            try:
                selected = owning_branch(conn, selected)
            except ValueError as exc:
                abort(400, str(exc))
        locations = branch_options(conn)
        fold = "LOWER" if getattr(conn, "backend", "sqlite") == "postgres" else "casefold"
        fold_query = query.lower() if fold == "LOWER" else query.casefold()
        conn.create_function("casefold", 1, str.casefold, deterministic=True)
        terms = fold_query, re.sub(r"[\s-]+", "", fold_query)
        fts_condition = ""
        fts_params = ()
        if getattr(conn, "backend", "sqlite") == "sqlite" and query:
            normalized_query = re.sub(r"[\s-]+", "", query)
            tokens = ([normalized_query] if re.fullmatch(r"[0-9Xx]+", normalized_query)
                      else re.findall(r"[A-Za-z0-9]+", query))
            if tokens:
                fts_query = " ".join(token + "*" for token in tokens)
                fts_condition = " AND b.book_id IN (SELECT book_id FROM catalog_fts WHERE catalog_fts MATCH ?)"
                fts_params = (fts_query,)
        shelf_expression = (
            "STRING_AGG(DISTINCT br.name || CASE WHEN c.shelf <> '' THEN ' ? ' || c.shelf ELSE '' END, ', ')"
            if fold == "LOWER" else
            "GROUP_CONCAT(DISTINCT CASE WHEN t.transfer_id IS NULL THEN br.name || CASE WHEN c.shelf <> '' THEN ' ? ' || c.shelf ELSE '' END END)"
        )
        sql = f"""
            SELECT b.book_id, b.title, b.author, b.isbn, b.subject, b.cover_url,
                   MAX(d.digital_id) AS digital_id, MAX(d.format) AS digital_format,
                   COUNT(CASE WHEN c.status = 'available' AND r.reservation_id IS NULL AND t.transfer_id IS NULL THEN 1 END) AS available,
                   {shelf_expression} AS shelves
            FROM books b JOIN book_copies c USING (book_id)
            JOIN branches br ON br.branch_id = c.branch_id
            LEFT JOIN copy_transfers t ON t.copy_id = c.copy_id AND t.state = 'in_transit'
            LEFT JOIN digital_editions d ON d.book_id = b.book_id AND d.active = 1
            LEFT JOIN reservations r ON r.copy_id = c.copy_id AND r.status = 'ready' AND r.expires_at > CURRENT_TIMESTAMP
            WHERE c.status <> 'withdrawn' AND (? IS NULL OR c.branch_id = ?) AND (
                ? = '' OR INSTR({fold}(b.title), ?) > 0 OR INSTR({fold}(b.author), ?) > 0
                OR INSTR({fold}(b.subject), ?) > 0
                OR (? <> '' AND INSTR({fold}(b.isbn), ?) > 0)
            )
            AND (? = '' OR INSTR({fold}(b.author), {fold}(?)) > 0)
            AND (? = '' OR INSTR({fold}(b.subject), {fold}(?)) > 0)
            {fts_condition}
            GROUP BY b.book_id
        """
        params = (selected, selected, *([terms[0]] * 4), terms[1], terms[1],
                  author, author, subject, subject, *fts_params)
        if availability == "available":
            sql += " HAVING COUNT(CASE WHEN c.status = 'available' AND r.reservation_id IS NULL AND t.transfer_id IS NULL THEN 1 END) > 0"
        elif availability == "unavailable":
            sql += " HAVING COUNT(CASE WHEN c.status = 'available' AND r.reservation_id IS NULL AND t.transfer_id IS NULL THEN 1 END) = 0"
        sql += f" ORDER BY {SORT_OPTIONS[sort]} LIMIT 26 OFFSET ?"
        books = conn.execute(sql, (*params, (page - 1) * CATALOG_PAGE_SIZE)).fetchall()
        facet_subjects = conn.execute(
            """SELECT b.subject, COUNT(DISTINCT b.book_id) AS count
               FROM books b JOIN book_copies c USING (book_id)
               WHERE c.status <> 'withdrawn' AND TRIM(b.subject) <> ''
               GROUP BY b.subject ORDER BY count DESC, b.subject COLLATE NOCASE LIMIT 8"""
        ).fetchall()
        facet_branches = conn.execute(
            """SELECT br.branch_id, br.name, COUNT(DISTINCT c.book_id) AS count
               FROM branches br JOIN book_copies c USING (branch_id)
               WHERE c.status <> 'withdrawn'
               GROUP BY br.branch_id ORDER BY br.name COLLATE NOCASE"""
        ).fetchall()
        availability_counts = conn.execute(
            """SELECT COUNT(DISTINCT b.book_id) AS total,
                      COUNT(DISTINCT CASE WHEN c.status = 'available' AND t.transfer_id IS NULL THEN b.book_id END) AS available
               FROM books b JOIN book_copies c USING (book_id)
               LEFT JOIN copy_transfers t ON t.copy_id = c.copy_id AND t.state = 'in_transit'
               WHERE c.status <> 'withdrawn'"""
        ).fetchone()
        favorite_book_ids = set()
        if session.get("member_id"):
            favorite_book_ids = {
                row["book_id"] for row in conn.execute(
                    "SELECT book_id FROM member_favorites WHERE member_id = ?",
                    (session["member_id"],),
                ).fetchall()
            }
    return render_template("public-catalog.html", books=books[:CATALOG_PAGE_SIZE], more=len(books) > CATALOG_PAGE_SIZE,
                           q=query, author=author, subject=subject, availability=availability, sort=sort, page=page,
                           branches=locations, selected=selected, facet_subjects=facet_subjects,
                           facet_branches=facet_branches, availability_counts=availability_counts,
                           favorite_book_ids=favorite_book_ids)


@catalog.get("/catalog/availability/<int:book_id>")
def availability(book_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        book = conn.execute(
            "SELECT book_id, title, author, subject, cover_url FROM books WHERE book_id = ?", (book_id,)
        ).fetchone()
        if book is None:
            abort(404)
        branches = conn.execute("""
            SELECT br.branch_id, br.name, br.campus,
                   COUNT(DISTINCT c.copy_id) AS total,
                   COUNT(DISTINCT CASE WHEN c.status = 'available'
                       AND t.transfer_id IS NULL AND r.reservation_id IS NULL THEN c.copy_id END) AS available
            FROM branches br JOIN book_copies c USING (branch_id)
            LEFT JOIN copy_transfers t ON t.copy_id = c.copy_id AND t.state = 'in_transit'
            LEFT JOIN reservations r ON r.copy_id = c.copy_id AND r.status = 'ready' AND r.expires_at > CURRENT_TIMESTAMP
            WHERE c.book_id = ? AND c.status <> 'withdrawn'
            GROUP BY br.branch_id ORDER BY br.name COLLATE NOCASE
        """, (book_id,)).fetchall()
    return render_template("catalog-availability.html", book=book, branches=branches)


@catalog.post("/books/<int:book_id>/digital")
@admin_required
def save_digital_edition(book_id):
    format_name = request.form.get("format", "").strip().lower()
    resource_url = request.form.get("resource_url", "").strip()
    active = 1 if request.form.get("active") == "on" else 0
    parsed = urlparse(resource_url)
    valid_url = (
        (resource_url.startswith("/") and not resource_url.startswith("//"))
        or (parsed.scheme in ("http", "https") and bool(parsed.netloc))
    )
    if format_name not in ("pdf", "epub", "link") or not 1 <= len(resource_url) <= 2048 or not valid_url:
        abort(400, "Choose PDF, ePub, or link and enter a valid HTTPS or local resource URL.")
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        if not conn.execute("SELECT 1 FROM books WHERE book_id = ?", (book_id,)).fetchone():
            abort(404)
        conn.execute("""
            INSERT INTO digital_editions (book_id, format, resource_url, active, created_by)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(book_id) DO UPDATE SET format = excluded.format,
                resource_url = excluded.resource_url, active = excluded.active,
                updated_at = CURRENT_TIMESTAMP
        """, (book_id, format_name, resource_url, active, g.staff["user_id"]))
    return redirect(url_for("catalog.copies", book_id=book_id))


@catalog.post("/books/<int:book_id>/metadata")
def update_metadata(book_id):
    try:
        values = book_metadata(request.form.get("isbn", ""), request.form.get("subject", ""))
    except ValueError as exc:
        abort(400, str(exc))
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        changed = conn.execute("UPDATE books SET isbn = ?, subject = ? WHERE book_id = ?", (*values, book_id))
        if not changed.rowcount:
            abort(404)
    return redirect(url_for("catalog.copies", book_id=book_id))


@catalog.post("/books/<int:book_id>/metadata/lookup")
def lookup_book_metadata(book_id):
    payload = request.get_json(silent=True) or request.form
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        book = conn.execute("SELECT book_id, title, author, isbn, subject FROM books WHERE book_id = ?", (book_id,)).fetchone()
    if book is None:
        abort(404)
    try:
        metadata = lookup_isbn(payload.get("isbn") or book["isbn"])
    except MetadataLookupError as exc:
        if request.is_json or request.accept_mimetypes.best == "application/json":
            return jsonify(error=str(exc)), 502
        abort(502, str(exc))

    overwrite = str(payload.get("overwrite", "")).lower() in {"1", "true", "yes", "on"}
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        if overwrite:
            conn.execute(
                """UPDATE books SET isbn = ?, title = ?, author = ?, subject = ?, cover_url = ?,
                   metadata_source = ?, metadata_checked_at = CURRENT_TIMESTAMP WHERE book_id = ?""",
                (metadata["isbn"], metadata["title"], metadata["author"], metadata["subject"],
                 metadata["cover_url"], metadata["source_url"], book_id),
            )
        else:
            conn.execute(
                """UPDATE books SET isbn = ?, cover_url = ?, metadata_source = ?,
                   metadata_checked_at = CURRENT_TIMESTAMP WHERE book_id = ?""",
                (metadata["isbn"], metadata["cover_url"], metadata["source_url"], book_id),
            )
    if request.is_json or request.accept_mimetypes.best == "application/json":
        return jsonify(message="ISBN metadata found.", book_id=book_id, metadata=metadata)
    return redirect(url_for("catalog.copies", book_id=book_id))
