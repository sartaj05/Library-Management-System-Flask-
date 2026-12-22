"""Staff bulk operations for catalog maintenance and member administration."""

from contextlib import closing

from flask import Blueprint, abort, current_app, g, redirect, render_template, request, url_for

from ..database import connect_db
from ..services.library import withdraw_book
from .audit import reason_from_form, staff_event
from .members import MEMBER_TYPES
from .staff import admin_required, permission_required


bulk_actions = Blueprint("bulk_actions", __name__)

MAX_SELECTION = 100
PAGE_SIZE = 200
CATALOG_ACTIONS = {"set_subject", "set_author", "clear_subject", "withdraw"}
MEMBER_ACTIONS = {"activate", "deactivate", "set_type"}


def _selected_ids(field_name):
    values = request.form.getlist(field_name)
    if not values or len(values) > MAX_SELECTION:
        abort(400, f"Select between 1 and {MAX_SELECTION} records.")
    selected = []
    for value in values:
        try:
            record_id = int(value)
        except (TypeError, ValueError):
            abort(400, "Selected record IDs must be valid numbers.")
        if record_id < 1:
            abort(400, "Selected record IDs must be positive numbers.")
        if record_id not in selected:
            selected.append(record_id)
    if not selected:
        abort(400, "Select at least one record.")
    return selected


def _redirect_with_notice(message, tone="success"):
    return redirect(url_for("bulk_actions.bulk_actions_page", notice=message, notice_tone=tone))


@bulk_actions.get("/staff/bulk-actions")
@permission_required("inventory")
def bulk_actions_page():
    catalog_query = request.args.get("catalog_q", "").strip()[:160]
    member_query = request.args.get("member_q", "").strip()[:160]
    member_status = request.args.get("member_status", "all")
    if member_status not in {"all", "active", "inactive"}:
        abort(400, "Choose a valid member status filter.")

    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        catalog_where = ""
        catalog_params = []
        if catalog_query:
            term = f"%{catalog_query}%"
            catalog_where = "WHERE b.title LIKE ? OR b.author LIKE ? OR b.isbn LIKE ? OR b.subject LIKE ?"
            catalog_params.extend([term] * 4)
        books = conn.execute(
            f"""
            SELECT b.book_id, b.title, b.author, b.isbn, b.subject,
                   COALESCE(SUM(CASE WHEN c.status <> 'withdrawn' THEN 1 ELSE 0 END), 0) AS active_copies,
                   COALESCE(SUM(CASE WHEN c.status = 'loaned' THEN 1 ELSE 0 END), 0) AS loaned_copies
            FROM books b LEFT JOIN book_copies c ON c.book_id = b.book_id
            {catalog_where}
            GROUP BY b.book_id, b.title, b.author, b.isbn, b.subject
            ORDER BY b.title COLLATE NOCASE, b.book_id
            LIMIT ?
            """,
            (*catalog_params, PAGE_SIZE + 1),
        ).fetchall()

        members = []
        members_more = False
        if g.staff["role"] == "admin":
            member_where = []
            member_params = []
            if member_query:
                term = f"%{member_query}%"
                member_where.append(
                    "(m.name LIKE ? OR m.email LIKE ? OR COALESCE(m.institution_id, '') LIKE ?)"
                )
                member_params.extend([term] * 3)
            if member_status != "all":
                member_where.append("m.active = ?")
                member_params.append(1 if member_status == "active" else 0)
            where_sql = f"WHERE {' AND '.join(member_where)}" if member_where else ""
            members = conn.execute(
                f"""
                SELECT m.member_id, m.name, m.email, m.member_type, m.institution_id, m.active
                FROM members m
                {where_sql}
                ORDER BY m.name COLLATE NOCASE, m.member_id
                LIMIT ?
                """,
                (*member_params, PAGE_SIZE + 1),
            ).fetchall()
            members_more = len(members) > PAGE_SIZE
            members = members[:PAGE_SIZE]

    books_more = len(books) > PAGE_SIZE
    books = books[:PAGE_SIZE]
    return render_template(
        "bulk-actions.html",
        books=books,
        books_more=books_more,
        catalog_query=catalog_query,
        members=members,
        members_more=members_more,
        member_query=member_query,
        member_status=member_status,
        notice=request.args.get("notice", "").strip()[:240],
        notice_tone=request.args.get("notice_tone", "success"),
        max_selection=MAX_SELECTION,
    )


@bulk_actions.post("/staff/bulk-actions/catalog")
@permission_required("inventory")
def apply_catalog_bulk_action():
    selected = _selected_ids("book_ids")
    action = request.form.get("action", "")
    if action not in CATALOG_ACTIONS:
        abort(400, "Choose a valid catalog action.")
    reason = reason_from_form()
    subject = request.form.get("subject", "").strip()
    author = request.form.get("author", "").strip()
    if action == "set_subject" and len(subject) > 120:
        abort(400, "Subject must contain at most 120 characters.")
    if action == "set_author" and not 1 <= len(author) <= 120:
        abort(400, "Author must contain between 1 and 120 characters.")

    updated = 0
    skipped = 0
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        for book_id in selected:
            book = conn.execute("SELECT book_id FROM books WHERE book_id = ?", (book_id,)).fetchone()
            if book is None:
                skipped += 1
                continue
            if action == "set_subject":
                conn.execute("UPDATE books SET subject = ? WHERE book_id = ?", (subject, book_id))
            elif action == "clear_subject":
                conn.execute("UPDATE books SET subject = '' WHERE book_id = ?", (book_id,))
            elif action == "set_author":
                conn.execute("UPDATE books SET author = ? WHERE book_id = ?", (author, book_id))
            elif not withdraw_book(conn, book_id):
                skipped += 1
                continue
            updated += 1
            staff_event(conn, "Bulk catalog action", "catalog", book_id, f"{action}: {reason}")

    message = f"Updated {updated} catalog record{'s' if updated != 1 else ''}."
    if skipped:
        message += f" {skipped} record{'s' if skipped != 1 else ''} skipped because it was missing or in circulation."
    return _redirect_with_notice(message, "warning" if skipped else "success")


@bulk_actions.post("/staff/bulk-actions/members")
@admin_required
def apply_member_bulk_action():
    selected = _selected_ids("member_ids")
    action = request.form.get("action", "")
    if action not in MEMBER_ACTIONS:
        abort(400, "Choose a valid member action.")
    reason = reason_from_form()
    member_type = request.form.get("member_type", "")
    if action == "set_type" and member_type not in MEMBER_TYPES:
        abort(400, "Choose a valid member type.")

    updated = 0
    skipped = 0
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        for member_id in selected:
            member = conn.execute("SELECT member_id FROM members WHERE member_id = ?", (member_id,)).fetchone()
            if member is None:
                skipped += 1
                continue
            if action == "set_type":
                conn.execute("UPDATE members SET member_type = ? WHERE member_id = ?", (member_type, member_id))
            else:
                active = 1 if action == "activate" else 0
                conn.execute(
                    """
                    UPDATE members SET active = ?,
                        deactivated_at = CASE WHEN ? = 1 THEN NULL ELSE COALESCE(deactivated_at, CURRENT_TIMESTAMP) END
                    WHERE member_id = ?
                    """,
                    (active, active, member_id),
                )
                if not active:
                    conn.execute(
                        "UPDATE member_credentials SET session_version = session_version + 1 WHERE member_id = ?",
                        (member_id,),
                    )
                    conn.execute(
                        "UPDATE institutional_identities SET session_version = session_version + 1 WHERE member_id = ?",
                        (member_id,),
                    )
            updated += 1
            staff_event(conn, "Bulk member action", "member", member_id, f"{action}: {reason}")

    message = f"Updated {updated} member record{'s' if updated != 1 else ''}."
    if skipped:
        message += f" {skipped} record{'s' if skipped != 1 else ''} skipped because it was missing."
    return _redirect_with_notice(message, "warning" if skipped else "success")
