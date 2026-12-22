import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta

from flask import Blueprint, abort, current_app, g, redirect, render_template, request, url_for

from .audit import reason_from_form, staff_event
from .branching import transfer_pending
from ..database import connect_db
from .finance import fines_enabled, payment_token
from .members import eligibility_error
from .reservations import refresh_title
from .staff import admin_required, permission_required

circulation = Blueprint("circulation", __name__)


def record_event(conn, borrow_id, action, note="", *, staff_id=None):
    actor_id = staff_id if staff_id is not None else g.staff["user_id"]
    conn.execute(
        "INSERT INTO loan_events (borrow_id, staff_id, action, note) VALUES (?, ?, ?, ?)",
        (borrow_id, actor_id, action, note),
    )
    staff_event(conn, action, "loan", borrow_id, note or action, staff_id=actor_id)


class CirculationError(ValueError):
    pass


def available_copy(conn, book_id, member_id, branch_id=None):
    refresh_title(conn, book_id)
    return conn.execute("""
        SELECT c.* FROM book_copies c LEFT JOIN reservations r
            ON r.copy_id = c.copy_id AND r.status = 'ready'
        WHERE c.book_id = ? AND c.status = 'available' AND (r.member_id = ? OR r.member_id IS NULL)
        AND (? IS NULL OR c.branch_id = ?) AND NOT EXISTS (
            SELECT 1 FROM copy_transfers t WHERE t.copy_id = c.copy_id AND t.state = 'in_transit'
        )
        ORDER BY r.member_id IS NULL, c.copy_id LIMIT 1
    """, (book_id, member_id, branch_id, branch_id)).fetchone()


def check_out(conn, member, copy, semester=None, *, staff_id=None):
    if error := eligibility_error(member):
        raise CirculationError(error)
    if copy is None or copy["status"] != "available" or transfer_pending(conn, copy["copy_id"]):
        raise CirculationError("This copy is unavailable.")
    member_id = member["member_id"]
    policy = conn.execute("SELECT * FROM loan_policies WHERE member_type = ?", (member["member_type"],)).fetchone()
    open_loans = conn.execute("""
        SELECT COUNT(*) FROM borrowing WHERE member_id = ? AND return_date IS NULL AND voided_at IS NULL
    """, (member_id,)).fetchone()[0]
    if open_loans >= policy["loan_limit"]:
        raise CirculationError("This member has reached their open loan limit.")
    refresh_title(conn, copy["book_id"])
    hold = conn.execute(
        "SELECT member_id FROM reservations WHERE copy_id = ? AND status = 'ready'", (copy["copy_id"],)
    ).fetchone()
    if hold and hold["member_id"] != member_id:
        raise CirculationError("This copy is held for another member.")
    now = datetime.now()
    due_date = semester["ends_on"] if semester else (now.date() + timedelta(days=policy["loan_days"])).isoformat()
    if member["expires_on"]:
        due_date = min(due_date, member["expires_on"])
    borrow_id = conn.execute("""
        INSERT INTO borrowing (member_id, book_id, copy_id, borrow_date, due_date, loan_days,
                               renewal_limit, daily_fee_cents, fine_grace_days, fine_max_cents,
                               semester_id, checkout_branch_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        member_id, copy["book_id"], copy["copy_id"], now.isoformat(sep=" ", timespec="seconds"),
        due_date, policy["loan_days"], 0 if semester else policy["renewal_limit"],
        policy["daily_fee_cents"] if fines_enabled(conn) else 0, policy["grace_days"], policy["max_fee_cents"],
        semester["semester_id"] if semester else None, copy["branch_id"],
    )).lastrowid
    conn.execute("UPDATE book_copies SET status = 'loaned' WHERE copy_id = ?", (copy["copy_id"],))
    conn.execute("""
        UPDATE reservations SET status = 'fulfilled' WHERE book_id = ? AND member_id = ? AND status IN ('waiting', 'ready')
    """, (copy["book_id"], member_id))
    refresh_title(conn, copy["book_id"])
    record_event(conn, borrow_id, "Checked out", f"Semester: {semester['name']}" if semester else "", staff_id=staff_id)
    return {"borrow_id": borrow_id, "accession": copy["accession"], "due_date": due_date}


def check_in(conn, loan):
    now = datetime.now()
    return_date = now.isoformat(sep=" ", timespec="seconds")
    borrow_id = loan["borrow_id"]
    charge = 0
    if loan["due_date"] and loan["daily_fee_cents"] and fines_enabled(conn):
        days = (now.date() - date.fromisoformat(loan["due_date"])).days
        charge = max(0, days - loan["fine_grace_days"]) * loan["daily_fee_cents"]
        if loan["fine_max_cents"]:
            charge = min(charge, loan["fine_max_cents"])
    conn.execute("UPDATE borrowing SET return_date = ? WHERE borrow_id = ?", (return_date, borrow_id))
    if loan["copy_id"] is not None:
        conn.execute("UPDATE book_copies SET status = 'available' WHERE copy_id = ? AND status = 'loaned'", (loan["copy_id"],))
    if charge:
        conn.execute(
            """INSERT INTO latefee (borrow_id, date, fees, charge_cents) VALUES (?, ?, ?, ?)
               ON CONFLICT(borrow_id) DO UPDATE SET
                   fees = latefee.fees + excluded.fees,
                   charge_cents = latefee.charge_cents + excluded.charge_cents""",
            (borrow_id, return_date, charge / 100, charge),
        )
    refresh_title(conn, loan["book_id"])
    record_event(conn, borrow_id, "Returned")
    return {"borrow_date": loan["borrow_date"], "return_date": return_date, "late_fee": charge / 100}


@circulation.get("/loans/<int:borrow_id>")
@permission_required("circulation")
def loan_details(borrow_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        loan = conn.execute("""
            SELECT l.*, c.accession, b.title, m.name AS member, br.name AS branch
            FROM borrowing l
            LEFT JOIN books b USING (book_id)
            LEFT JOIN members m USING (member_id)
            LEFT JOIN book_copies c USING (copy_id)
            LEFT JOIN branches br ON br.branch_id = l.checkout_branch_id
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
        renewal_requests = conn.execute(
            "SELECT * FROM renewal_requests WHERE borrow_id = ? ORDER BY request_id DESC", (borrow_id,)
        ).fetchall()
    return render_template("loan.html", loan=loan, events=events, fine=fine, member_renewals=member_renewals,
                           renewal_requests=renewal_requests, payments=payments, submission=payment_token())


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
                current = conn.execute("SELECT * FROM loan_policies WHERE member_type = ?", (member_type,)).fetchone()
                if current is None:
                    abort(404)
                values = [
                    int(request.form.get(name, current[name]))
                    for name in ("loan_days", "loan_limit", "renewal_limit", "daily_fee_cents",
                                 "grace_days", "max_fee_cents", "lost_fee_cents", "damaged_fee_cents")
                ]
                with conn:
                    changed = conn.execute("""
                        UPDATE loan_policies SET loan_days = ?, loan_limit = ?,
                            renewal_limit = ?, daily_fee_cents = ?, grace_days = ?, max_fee_cents = ?,
                            lost_fee_cents = ?, damaged_fee_cents = ? WHERE member_type = ?
                    """, (*values, member_type))
                    if not changed.rowcount:
                        abort(404)
            except (ValueError, OverflowError, sqlite3.IntegrityError):
                error = "Enter values within the ranges shown."
            else:
                return redirect(url_for("circulation.policies"))
        rules = conn.execute("SELECT * FROM loan_policies ORDER BY member_type").fetchall()
    return render_template("loan-policies.html", rules=rules, error=error), 400 if error else 200



def renewal_due_date(conn, loan):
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
        SELECT 1 FROM reservations WHERE book_id = ? AND member_id <> ? AND branch_id = ? AND status = 'waiting'
    """, (loan["book_id"], loan["member_id"], loan["checkout_branch_id"])).fetchone():
        raise ValueError("Another member is waiting for this title.")
    new_due_date = due_date + timedelta(days=loan["loan_days"])
    if member["expires_on"]:
        new_due_date = min(new_due_date, date.fromisoformat(member["expires_on"]))
    if new_due_date <= due_date:
        raise ValueError("Renew the membership before extending this loan.")
    return new_due_date.isoformat()


def extend_loan(conn, loan):
    new_due_date = renewal_due_date(conn, loan)
    conn.execute(
        "UPDATE borrowing SET due_date = ?, renewals = renewals + 1 WHERE borrow_id = ?",
        (new_due_date, loan["borrow_id"]),
    )
    return new_due_date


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


@circulation.get("/renewal-requests")
@permission_required("circulation")
def renewal_requests():
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        rows = conn.execute("""
            SELECT r.*, b.title, m.name AS member, c.accession
            FROM renewal_requests r JOIN borrowing l USING (borrow_id)
            LEFT JOIN books b USING (book_id) LEFT JOIN members m USING (member_id)
            LEFT JOIN book_copies c USING (copy_id)
            ORDER BY r.status = 'pending' DESC, r.requested_at DESC, r.request_id DESC
        """).fetchall()
    return render_template("renewal-requests.html", requests=rows)


@circulation.post("/renewal-requests/<int:request_id>/<action>")
@permission_required("circulation")
def review_renewal(request_id, action):
    if action not in ("approve", "deny"):
        abort(400)
    note = request.form.get("note", "").strip()[:500]
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        renewal = conn.execute(
            "SELECT * FROM renewal_requests WHERE request_id = ? AND status = 'pending'", (request_id,)
        ).fetchone()
        if renewal is None:
            abort(409, "This renewal request is already closed.")
        if action == "deny":
            conn.execute(
                "UPDATE renewal_requests SET status = 'denied', reviewed_at = CURRENT_TIMESTAMP, reviewed_by = ?, review_note = ? WHERE request_id = ?",
                (g.staff["user_id"], note or "Denied by staff", request_id),
            )
        else:
            loan = conn.execute("SELECT * FROM borrowing WHERE borrow_id = ?", (renewal["borrow_id"],)).fetchone()
            try:
                new_due = renewal_due_date(conn, loan)
            except (ValueError, TypeError) as exc:
                conn.execute(
                    "UPDATE renewal_requests SET status = 'denied', reviewed_at = CURRENT_TIMESTAMP, reviewed_by = ?, review_note = ? WHERE request_id = ?",
                    (g.staff["user_id"], str(exc), request_id),
                )
            else:
                conn.execute(
                    "UPDATE borrowing SET due_date = ?, renewals = renewals + 1 WHERE borrow_id = ?",
                    (new_due, renewal["borrow_id"]),
                )
                conn.execute(
                    "INSERT INTO member_renewals (borrow_id, old_due_date, new_due_date) VALUES (?, ?, ?)",
                    (renewal["borrow_id"], loan["due_date"], new_due),
                )
                conn.execute(
                    "UPDATE renewal_requests SET status = 'approved', reviewed_at = CURRENT_TIMESTAMP, reviewed_by = ?, review_note = ? WHERE request_id = ?",
                    (g.staff["user_id"], note, request_id),
                )
                record_event(conn, renewal["borrow_id"], "Renewed", f"Approved member request through {new_due}")
    return redirect(url_for("circulation.renewal_requests"))
