import sqlite3
from contextlib import closing
from datetime import date, timedelta

from flask import Blueprint, abort, current_app, g, redirect, render_template, request, url_for

from audit import reason_from_form, staff_event
from database import connect_db
from finance import payment_token
from members import eligibility_error
from reservations import refresh_title
from staff import admin_required

circulation = Blueprint("circulation", __name__)


def record_event(conn, borrow_id, action, note=""):
    conn.execute(
        "INSERT INTO loan_events (borrow_id, staff_id, action, note) VALUES (?, ?, ?, ?)",
        (borrow_id, g.staff["user_id"], action, note),
    )
    staff_event(conn, action, "loan", borrow_id, note or action)


@circulation.get("/loans/<int:borrow_id>")
def loan_details(borrow_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        loan = conn.execute("""
            SELECT l.*, c.accession, b.title, m.name AS member
            FROM borrowing l
            LEFT JOIN books b USING (book_id)
            LEFT JOIN members m USING (member_id)
            LEFT JOIN book_copies c USING (copy_id)
            WHERE l.borrow_id = ?
        """, (borrow_id,)).fetchone()
        if loan is None:
            abort(404)
        events = conn.execute("""
            SELECT e.*, u.username FROM loan_events e JOIN users u ON u.user_id = e.staff_id
            WHERE e.borrow_id = ? ORDER BY event_id DESC
        """, (borrow_id,)).fetchall()
        fine = conn.execute("SELECT * FROM fine_balances WHERE borrow_id = ?", (borrow_id,)).fetchone()
        payments = conn.execute("""
            SELECT * FROM fine_payments WHERE borrow_id = ? ORDER BY payment_id DESC
        """, (borrow_id,)).fetchall()
        member_renewals = conn.execute("""
            SELECT * FROM member_renewals WHERE borrow_id = ? ORDER BY renewal_id DESC
        """, (borrow_id,)).fetchall()
    return render_template("loan.html", loan=loan, events=events, fine=fine, member_renewals=member_renewals,
                           payments=payments, submission=payment_token())


@circulation.post("/loans/<int:borrow_id>/void")
@admin_required
def void_checkout(borrow_id):
    note = reason_from_form()
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        loan = conn.execute(
            "SELECT copy_id, book_id FROM borrowing WHERE borrow_id = ? AND return_date IS NULL AND voided_at IS NULL",
            (borrow_id,),
        ).fetchone()
        if loan is None:
            abort(409, "Only an open checkout can be voided.")
        conn.execute("UPDATE borrowing SET voided_at = CURRENT_TIMESTAMP WHERE borrow_id = ?", (borrow_id,))
        if loan["copy_id"] is not None:
            conn.execute("UPDATE book_copies SET status = 'available' WHERE copy_id = ? AND status = 'loaned'", (loan["copy_id"],))
        refresh_title(conn, loan["book_id"])
        record_event(conn, borrow_id, "Checkout voided", note)
    return redirect(url_for("circulation.loan_details", borrow_id=borrow_id))


@circulation.route("/loan-policies", methods=("GET", "POST"))
@admin_required
def policies():
    error = None
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        if request.method == "POST":
            member_type = request.form.get("member_type", "")
            try:
                values = [
                    int(request.form.get(name, ""))
                    for name in ("loan_days", "loan_limit", "renewal_limit", "daily_fee_cents")
                ]
                with conn:
                    changed = conn.execute("""
                        UPDATE loan_policies SET loan_days = ?, loan_limit = ?,
                            renewal_limit = ?, daily_fee_cents = ? WHERE member_type = ?
                    """, (*values, member_type))
                    if not changed.rowcount:
                        abort(404)
            except (ValueError, OverflowError, sqlite3.IntegrityError):
                error = "Enter values within the ranges shown."
            else:
                return redirect(url_for("circulation.policies"))
        rules = conn.execute("SELECT * FROM loan_policies ORDER BY member_type").fetchall()
    return render_template("loan-policies.html", rules=rules, error=error), 400 if error else 200



def extend_loan(conn, loan):
    old_due = loan["due_date"]
    if loan["return_date"] or loan["voided_at"] or not old_due:
        raise ValueError("Only an open loan with a due date can be renewed.")
    due_date = date.fromisoformat(old_due)
    if due_date < date.today() or loan["renewals"] >= loan["renewal_limit"]:
        raise ValueError("This loan is overdue or has reached its renewal limit.")
    member = conn.execute("SELECT * FROM members WHERE member_id = ?", (loan["member_id"],)).fetchone()
    if member is None or eligibility_error(member):
        raise ValueError("Only active memberships can renew loans.")
    refresh_title(conn, loan["book_id"])
    if conn.execute("""
        SELECT 1 FROM reservations WHERE book_id = ? AND member_id <> ? AND status = 'waiting'
    """, (loan["book_id"], loan["member_id"])).fetchone():
        raise ValueError("Another member is waiting for this title.")
    new_due_date = due_date + timedelta(days=loan["loan_days"])
    if member["expires_on"]:
        new_due_date = min(new_due_date, date.fromisoformat(member["expires_on"]))
    if new_due_date <= due_date:
        raise ValueError("Renew the membership before extending this loan.")
    conn.execute(
        "UPDATE borrowing SET due_date = ?, renewals = renewals + 1 WHERE borrow_id = ?",
        (new_due_date.isoformat(), loan["borrow_id"]),
    )
    return new_due_date.isoformat()


@circulation.post("/loans/<int:borrow_id>/renew")
def renew_loan(borrow_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        loan = conn.execute("SELECT * FROM borrowing WHERE borrow_id = ?", (borrow_id,)).fetchone()
        if loan is None:
            abort(404)
        try:
            new_due = extend_loan(conn, loan)
        except ValueError as exc:
            abort(409, str(exc))
        record_event(conn, borrow_id, "Renewed", f"Due date changed from {loan['due_date']} to {new_due}")
    return redirect(url_for("circulation.loan_details", borrow_id=borrow_id))
