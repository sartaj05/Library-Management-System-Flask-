from contextlib import closing

from flask import Blueprint, abort, current_app, g, redirect, render_template, request, url_for

from ..database import connect_db
from .reservations import refresh_title
from .staff import admin_required

audit = Blueprint("audit", __name__)


def staff_event(conn, action, record_kind, record_id, reason, *, staff_id=None):
    conn.execute(
        "INSERT INTO staff_audit (staff_id, action, record_kind, record_id, reason) VALUES (?, ?, ?, ?, ?)",
        (g.staff["user_id"] if staff_id is None else staff_id, action, record_kind, record_id, reason),
    )


def reason_from_form():
    reason = request.form.get("reason", "").strip()
    if not 1 <= len(reason) <= 500:
        abort(400, "Enter a reason of 1 to 500 characters.")
    return reason


@audit.get("/staff/audit")
@admin_required
def history():
    page = request.args.get("page", 1, type=int)
    kind = request.args.get("kind", "")
    if not 1 <= page <= 100000 or kind not in ("", "loan", "fine", "copy", "stocktake", "finance", "acquisition", "integration", "branch", "transfer"):
        abort(400)
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        events = conn.execute("""
            SELECT a.*, u.username FROM staff_audit a JOIN users u ON u.user_id = a.staff_id
            WHERE (? = '' OR a.record_kind = ?) ORDER BY a.audit_id DESC LIMIT 51 OFFSET ?
        """, (kind, kind, (page - 1) * 50)).fetchall()
    return render_template("audit.html", events=events[:50], more=len(events) > 50, page=page, kind=kind)


@audit.post("/loans/<int:borrow_id>/waive-fine")
@admin_required
def waive_fine(borrow_id):
    reason = reason_from_form()
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        changed = conn.execute("""
            INSERT OR IGNORE INTO fine_waivers (borrow_id, staff_id, reason, waived_cents)
            SELECT borrow_id, ?, ?, balance_cents FROM fine_balances WHERE borrow_id = ? AND balance_cents > 0
        """, (g.staff["user_id"], reason, borrow_id))
        if not changed.rowcount:
            abort(409, "There is no outstanding fine to waive.")
        staff_event(conn, "Fine waived", "fine", borrow_id, reason)
    return redirect(url_for("circulation.loan_details", borrow_id=borrow_id))


@audit.post("/copies/<int:copy_id>/lost")
@admin_required
def mark_lost(copy_id):
    reason = reason_from_form()
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        copy = conn.execute("SELECT book_id, status FROM book_copies WHERE copy_id = ?", (copy_id,)).fetchone()
        if copy is None:
            abort(404)
        if copy["status"] == "withdrawn" or conn.execute(
                "SELECT 1 FROM copy_transfers WHERE copy_id = ? AND state = 'in_transit'", (copy_id,)
        ).fetchone():
            abort(409, "This copy is out of circulation or in transit.")
        loan = conn.execute("""
            SELECT l.borrow_id, m.member_type FROM borrowing l JOIN members m USING (member_id)
            WHERE l.copy_id = ? AND l.return_date IS NULL AND l.voided_at IS NULL
        """, (copy_id,)).fetchone()
        conn.execute(
            "UPDATE book_copies SET status = 'withdrawn', lost_at = CURRENT_TIMESTAMP WHERE copy_id = ?",
            (copy_id,),
        )
        if loan and conn.execute("SELECT fines_enabled FROM finance_settings WHERE settings_id = 1").fetchone()[0]:
            policy = conn.execute(
                "SELECT lost_fee_cents FROM loan_policies WHERE member_type = ?", (loan["member_type"],)
            ).fetchone()
            if policy and policy["lost_fee_cents"]:
                amount = policy["lost_fee_cents"]
                conn.execute("""
                    INSERT INTO latefee (borrow_id, date, fees, charge_cents) VALUES (?, CURRENT_TIMESTAMP, ?, ?)
                    ON CONFLICT(borrow_id) DO UPDATE SET
                        fees = latefee.fees + excluded.fees,
                        charge_cents = latefee.charge_cents + excluded.charge_cents
                """, (loan["borrow_id"], amount / 100, amount))
                staff_event(conn, "Lost copy penalty applied", "fine", loan["borrow_id"], reason)
        refresh_title(conn, copy["book_id"])
        staff_event(conn, "Copy marked lost", "copy", copy_id, reason)
    return redirect(url_for("catalog.copies", book_id=copy["book_id"]))
