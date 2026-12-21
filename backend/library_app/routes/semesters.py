import sqlite3
from contextlib import closing
from datetime import date

from flask import Blueprint, abort, current_app, redirect, render_template, request, url_for

from .branching import branch_options, owning_branch
from .circulation import CirculationError, available_copy, check_in, check_out
from ..database import connect_db
from .labels import scanned_id
from .reports import export_report
from .staff import admin_required

semesters = Blueprint("semesters", __name__)
CLEARANCE_COLUMNS = ("Student", "School ID", "Class", "Section", "Open term loans", "Outstanding library fines", "Clearance")


@semesters.get("/semesters")
def overview():
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        items = conn.execute("SELECT * FROM semesters ORDER BY starts_on DESC, name").fetchall()
    return render_template("semesters.html", items=items)


@semesters.post("/semesters")
@admin_required
def create():
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        name = request.form.get("name", "").strip()
        try:
            start = date.fromisoformat(request.form.get("starts_on", "")).isoformat()
            end = date.fromisoformat(request.form.get("ends_on", "")).isoformat()
            if not 1 <= len(name) <= 100 or start > end:
                raise ValueError
        except ValueError:
            abort(400, "Enter a name and valid dates in order.")
        try:
            with conn:
                conn.execute("INSERT INTO semesters (name, starts_on, ends_on) VALUES (?, ?, ?)", (name, start, end))
        except sqlite3.IntegrityError:
            abort(409, "This semester name is already in use.")
        return redirect(url_for("semesters.overview"))


def term_record(conn, semester_id):
    term = conn.execute("SELECT * FROM semesters WHERE semester_id = ?", (semester_id,)).fetchone()
    if term is None:
        abort(404)
    return term


@semesters.get("/semesters/<int:semester_id>")
def details(semester_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        term = term_record(conn, semester_id)
        locations = branch_options(conn)
        books = conn.execute("SELECT book_id, title, author FROM books ORDER BY title, author").fetchall()
        groups = conn.execute("""
            SELECT DISTINCT class_name FROM members WHERE member_type = 'student' AND active = 1 AND class_name <> ''
            ORDER BY class_name
        """).fetchall()
        loans = conn.execute("""
            SELECT l.*, m.name, b.title, c.accession FROM borrowing l JOIN members m USING (member_id)
            LEFT JOIN books b USING (book_id) LEFT JOIN book_copies c USING (copy_id)
            WHERE l.semester_id = ? AND l.voided_at IS NULL ORDER BY l.return_date IS NOT NULL, l.borrow_id DESC
        """, (semester_id,)).fetchall()
    return render_template("semester.html", term=term, books=books, groups=groups, loans=loans, branches=locations)


@semesters.post("/semesters/<int:semester_id>/issue")
def issue(semester_id):
    group = request.form.get("class_name", "").strip()
    section = request.form.get("section", "").strip()
    book_id = request.form.get("book_id", type=int)
    if not group or len(group) > 80 or len(section) > 80 or not book_id or not 0 < book_id < 10**18:
        abort(400, "Choose a class and textbook.")
    try:
        with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            term = term_record(conn, semester_id)
            branch_id = owning_branch(conn, request.form.get("branch_id"))
            if not term["starts_on"] <= date.today().isoformat() <= term["ends_on"]:
                abort(409, "Issue textbooks during the selected semester.")
            students = conn.execute("""
                SELECT * FROM members WHERE member_type = 'student' AND active = 1
                AND (expires_on IS NULL OR expires_on >= ?) AND class_name = ? COLLATE NOCASE
                AND (? = '' OR section = ? COLLATE NOCASE) ORDER BY member_id
            """, (date.today().isoformat(), group, section, section)).fetchall()
            if not students:
                abort(409, "No eligible students match this class and section.")
            for member in students:
                member_id = member["member_id"]
                conn.execute("""
                    INSERT OR IGNORE INTO semester_roster (semester_id, member_id, class_name, section)
                    VALUES (?, ?, ?, ?)
                """, (semester_id, member_id, member["class_name"], member["section"]))
                if conn.execute("""
                    SELECT 1 FROM borrowing WHERE semester_id = ? AND member_id = ? AND book_id = ? AND voided_at IS NULL
                """, (semester_id, member_id, book_id)).fetchone():
                    continue
                try:
                    check_out(conn, member, available_copy(conn, book_id, member_id, branch_id), semester=term)
                except CirculationError as exc:
                    raise CirculationError(f"Student {member['name']}: {exc} The batch was rolled back.") from exc
    except CirculationError as exc:
        abort(409, str(exc))
    except ValueError as exc:
        abort(400, str(exc))
    return redirect(url_for("semesters.details", semester_id=semester_id))


@semesters.post("/semesters/<int:semester_id>/collect")
def collect(semester_id):
    labels = list(dict.fromkeys(value.strip() for value in request.form.get("copies", "").splitlines() if value.strip()))
    if not 1 <= len(labels) <= 500:
        abort(400, "Scan or enter 1 to 500 copy labels.")
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        term_record(conn, semester_id)
        for label in labels:
            item = scanned_id("copy", label)
            copy = conn.execute("SELECT copy_id FROM book_copies WHERE copy_id = ?", (item,)).fetchone() if item else conn.execute(
                "SELECT copy_id FROM book_copies WHERE accession = ?", (label,)
            ).fetchone()
            loan = None if copy is None else conn.execute("""
                SELECT * FROM borrowing WHERE copy_id = ? AND semester_id = ? AND voided_at IS NULL
                ORDER BY return_date IS NULL DESC, borrow_id DESC LIMIT 1
            """, (copy["copy_id"], semester_id)).fetchone()
            if loan is None:
                abort(409, f"{label} does not match a textbook loan for this semester. The batch was rolled back.")
            if not loan["return_date"]:
                check_in(conn, loan)
    return redirect(url_for("semesters.details", semester_id=semester_id))


@semesters.get("/semesters/<int:semester_id>/clearance")
def clearance(semester_id):
    group = request.args.get("class_name", "").strip()[:80]
    section = request.args.get("section", "").strip()[:80]
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        term = term_record(conn, semester_id)
        records = conn.execute("""
            SELECT m.name, m.institution_id, r.class_name, r.section,
              (SELECT COUNT(*) FROM borrowing l WHERE l.semester_id = r.semester_id AND l.member_id = r.member_id
                   AND l.return_date IS NULL AND l.voided_at IS NULL) AS open_loans,
              (SELECT COALESCE(SUM(f.balance_cents), 0) FROM borrowing l JOIN fine_balances f USING (borrow_id)
                   WHERE l.member_id = r.member_id) AS balance
            FROM semester_roster r JOIN members m USING (member_id)
            WHERE r.semester_id = ? AND (? = '' OR r.class_name = ? COLLATE NOCASE)
            AND (? = '' OR r.section = ? COLLATE NOCASE) ORDER BY r.class_name, r.section, m.name
        """, (semester_id, group, group, section, section)).fetchall()
    rows = [(*row[:5], f"{row['balance']/100:.2f}", "Pending" if row["open_loans"] or row["balance"] else "Cleared")
            for row in records]
    format_name = request.args.get("format")
    if format_name == "csv":
        return export_report("semester-clearance", format_name, CLEARANCE_COLUMNS, rows)
    return render_template("clearance.html", term=term, rows=rows, columns=CLEARANCE_COLUMNS, group=group, section=section)
