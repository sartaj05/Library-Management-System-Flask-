import re
from contextlib import closing
from decimal import Decimal
from secrets import token_urlsafe

from flask import Blueprint, abort, current_app, g, redirect, render_template, request, url_for

from .audit import staff_event
from ..database import connect_db
from .staff import admin_required, permission_required

finance = Blueprint("finance", __name__)
METHODS = ("cash", "card", "bank", "other")


def fines_enabled(conn):
    return bool(conn.execute("SELECT fines_enabled FROM finance_settings WHERE settings_id = 1").fetchone()[0])


def money_cents(amount):
    if not re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]{1,2})?", amount):
        raise ValueError("Enter an amount with up to two decimal places.")
    return int(Decimal(amount) * 100)


def payment_token():
    return token_urlsafe(24)


def receipt_record(conn, payment_id, member_id=None):
    return conn.execute("""
        SELECT p.*, m.name, m.institution_id, b.title, u.username, f.balance_cents
        FROM fine_payments p JOIN borrowing l USING (borrow_id) JOIN users u ON u.user_id = p.staff_id
        JOIN fine_balances f USING (borrow_id) LEFT JOIN members m USING (member_id)
        LEFT JOIN books b USING (book_id)
        WHERE p.payment_id = ? AND (? IS NULL OR l.member_id = ?)
    """, (payment_id, member_id, member_id)).fetchone()


@finance.get("/fines")
@permission_required("finance")
def ledger():
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        items = conn.execute("""
            SELECT f.*, m.name, b.title FROM fine_balances f JOIN borrowing l USING (borrow_id)
            LEFT JOIN members m USING (member_id) LEFT JOIN books b USING (book_id)
            ORDER BY (f.balance_cents > 0) DESC, f.date DESC
        """).fetchall()
        enabled = fines_enabled(conn)
    return render_template("fines.html", items=items, enabled=enabled)


@finance.post("/fines/settings")
@admin_required
def settings():
    enabled = request.form.get("enabled")
    if enabled not in ("0", "1"):
        abort(400)
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        conn.execute("UPDATE finance_settings SET fines_enabled = ? WHERE settings_id = 1", (enabled,))
        staff_event(conn, "Fine setting changed", "finance", 1, "Enabled" if enabled == "1" else "Disabled")
    return redirect(url_for("finance.ledger"))


@finance.post("/loans/<int:borrow_id>/payments")
@permission_required("finance")
def record_payment(borrow_id):
    amount = request.form.get("amount", "").strip()
    method = request.form.get("method", "")
    reference = request.form.get("reference", "").strip()
    submission = request.form.get("submission", "")
    if method not in METHODS or len(reference) > 100 or not re.fullmatch(r"[A-Za-z0-9_-]{24,64}", submission):
        abort(400, "Enter a valid payment method and reference.")
    try:
        cents = money_cents(amount)
    except ValueError as exc:
        abort(400, str(exc))
    if cents <= 0:
        abort(400, "Payment must be greater than zero.")
    staff_id = g.staff["user_id"]
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute("SELECT * FROM fine_payments WHERE submission = ?", (submission,)).fetchone()
        if existing:
            if (existing["borrow_id"], existing["staff_id"], existing["amount_cents"], existing["method"],
                    existing["reference"]) != (borrow_id, staff_id, cents, method, reference):
                abort(409, "Refresh the loan before recording another payment.")
            payment_id = existing["payment_id"]
        else:
            charge = conn.execute("SELECT balance_cents FROM fine_balances WHERE borrow_id = ?", (borrow_id,)).fetchone()
            if charge is None:
                abort(404)
            if cents > charge["balance_cents"]:
                abort(409, "This payment exceeds the outstanding fine.")
            payment_id = conn.execute("""
                INSERT INTO fine_payments (borrow_id, staff_id, amount_cents, method, reference, submission)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (borrow_id, staff_id, cents, method, reference, submission)).lastrowid
            staff_event(conn, "Fine payment recorded", "fine", borrow_id, f"Payment {payment_id} ? {amount} ? {method}")
    return redirect(url_for("finance.receipt", payment_id=payment_id))


@finance.get("/payments/<int:payment_id>")
@permission_required("finance")
def receipt(payment_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        payment = receipt_record(conn, payment_id)
    if payment is None:
        abort(404)
    return render_template("receipt.html", payment=payment)
