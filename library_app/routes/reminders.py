import argparse
import smtplib
import sqlite3
import time
from contextlib import closing
from datetime import date

from flask import Blueprint, current_app, redirect, render_template, request, url_for

from ..database import connect_db
from ..services.mailer import check_mail_settings, send_email
from .reservations import deliver_ready_holds
from .staff import admin_required

reminders = Blueprint("reminders", __name__)

OPEN_LOANS = """
    SELECT l.borrow_id, l.due_date, m.name, m.email, m.class_name, m.department,
           COALESCE(b.title, '(Archived title)') AS title, c.accession
    FROM borrowing l JOIN members m USING (member_id)
    LEFT JOIN books b USING (book_id)
    LEFT JOIN book_copies c USING (copy_id)
    WHERE l.return_date IS NULL AND l.voided_at IS NULL AND l.due_date IS NOT NULL
"""


def settings(conn):
    return conn.execute("SELECT * FROM reminder_settings WHERE settings_id = 1").fetchone()


@reminders.get("/overdue")
def queue():
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        loans = conn.execute(
            OPEN_LOANS + " AND l.due_date < ? ORDER BY l.due_date, l.borrow_id", (date.today().isoformat(),)
        ).fetchall()
        rules = settings(conn)
        deliveries = conn.execute(
            "SELECT * FROM reminder_deliveries ORDER BY updated_at DESC LIMIT 20"
        ).fetchall()
    return render_template("overdue.html", loans=loans, rules=rules, deliveries=deliveries,
                           invalid=request.args.get("invalid") == "1")


@reminders.post("/overdue/settings")
@admin_required
def update_settings():
    try:
        due = int(request.form.get("due_lead_days", ""))
        overdue = int(request.form.get("overdue_repeat_days", ""))
        with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
            conn.execute(
                "UPDATE reminder_settings SET due_lead_days = ?, overdue_repeat_days = ?",
                (due, overdue),
            )
    except (ValueError, OverflowError, sqlite3.IntegrityError):
        return redirect(url_for("reminders.queue", invalid=1))
    return redirect(url_for("reminders.queue"))


def candidates(conn, today):
    rules = settings(conn)
    lead, repeat = rules["due_lead_days"], rules["overdue_repeat_days"]
    for row in conn.execute(OPEN_LOANS + " AND m.email <> '' AND m.active = 1"):
        days = (date.fromisoformat(row["due_date"]) - today).days
        if 0 <= days <= lead:
            kind, period = "Due soon", 0
        elif days < 0 and repeat:
            kind, period = "Overdue", (-days - 1) // repeat
        else:
            continue
        key = f"{row['borrow_id']}:{row['due_date']}:{kind}:{period}"
        yield key, kind, row


def deliver_reminders(path=None, today=None, deliver=send_email):
    today = today or date.today()
    with closing(connect_db(path)) as conn:
        notices = list(candidates(conn, today))
        sent = failed = 0
        for key, kind, row in notices:
            with conn:
                claim = conn.execute("""
                    INSERT INTO reminder_deliveries (notice_key, borrow_id, kind, status)
                    SELECT ?, ?, ?, 'sending' WHERE EXISTS (
                        SELECT 1 FROM borrowing l JOIN members m USING (member_id)
                        WHERE l.borrow_id = ? AND l.due_date = ? AND l.return_date IS NULL
                        AND l.voided_at IS NULL AND m.active = 1 AND m.email = ?
                    )
                    ON CONFLICT(notice_key) DO UPDATE SET status = 'sending',
                        updated_at = CURRENT_TIMESTAMP, attempts = attempts + 1
                    WHERE reminder_deliveries.status = 'failed' AND reminder_deliveries.attempts < 3
                        AND reminder_deliveries.updated_at <= datetime('now', '-1 hour')
                """, (key, row["borrow_id"], kind, row["borrow_id"], row["due_date"], row["email"]))
            if not claim.rowcount:
                continue
            try:
                deliver(
                    row["email"], f"Library reminder ? {kind}",
                    f"Hello {row['name']},\n\nYour loan for {row['title']} was due on {row['due_date']}."
                    if kind == "Overdue" else
                    f"Hello {row['name']},\n\nYour loan for {row['title']} is due on {row['due_date']}.",
                )
            except (OSError, smtplib.SMTPException, ValueError):
                status = "failed"
                failed += 1
            else:
                status = "sent"
                sent += 1
            with conn:
                conn.execute(
                    "UPDATE reminder_deliveries SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE notice_key = ?",
                    (status, key),
                )
    return sent, failed


def main():
    parser = argparse.ArgumentParser(description="Preview or send configured library reminders.")
    parser.add_argument("--send", action="store_true")
    parser.add_argument("--interval-minutes", type=int, choices=range(1, 1441), metavar="1?1440")
    args = parser.parse_args()
    if not args.send:
        with closing(connect_db()) as conn:
            print(f"{sum(1 for _ in candidates(conn, date.today()))} eligible reminder(s). No email sent.")
        return
    try:
        check_mail_settings()
    except ValueError as exc:
        parser.error(str(exc))
    while True:
        sent, failed = deliver_reminders()
        holds_sent, holds_failed = deliver_ready_holds()
        print(f"Reminders: {sent} sent, {failed} failed. Holds: {holds_sent} sent, {holds_failed} failed.", flush=True)
        if not args.interval_minutes:
            return
        time.sleep(args.interval_minutes * 60)


if __name__ == "__main__":
    main()
