from contextlib import closing

from flask import Blueprint, abort, current_app, g, redirect, render_template, request, url_for

from database import connect_db
from staff import admin_required

circulation = Blueprint("circulation", __name__)


def record_event(conn, borrow_id, action, note=""):
    conn.execute(
        "INSERT INTO loan_events (borrow_id, staff_id, action, note) VALUES (?, ?, ?, ?)",
        (borrow_id, g.staff["user_id"], action, note),
    )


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
    return render_template("loan.html", loan=loan, events=events)


@circulation.post("/loans/<int:borrow_id>/void")
@admin_required
def void_checkout(borrow_id):
    note = request.form.get("reason", "").strip()
    if not 1 <= len(note) <= 500:
        abort(400, "Enter a correction reason of 1 to 500 characters.")
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        loan = conn.execute(
            "SELECT copy_id FROM borrowing WHERE borrow_id = ? AND return_date IS NULL AND voided_at IS NULL",
            (borrow_id,),
        ).fetchone()
        if loan is None:
            abort(409, "Only an open checkout can be voided.")
        conn.execute("UPDATE borrowing SET voided_at = CURRENT_TIMESTAMP WHERE borrow_id = ?", (borrow_id,))
        if loan["copy_id"] is not None:
            conn.execute("UPDATE book_copies SET status = 'available' WHERE copy_id = ?", (loan["copy_id"],))
        record_event(conn, borrow_id, "Checkout voided", note)
    return redirect(url_for("circulation.loan_details", borrow_id=borrow_id))
