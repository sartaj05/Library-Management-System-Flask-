"""Idempotent automated overdue escalation delivery."""

from contextlib import closing
from datetime import date

from .mailer import send_email
from .notifications import DELIVERY_ERRORS
from ..database import connect_db


OPEN_OVERDUE_LOANS = """
    SELECT l.borrow_id, l.due_date, m.name, m.email,
           COALESCE(b.title, '(Archived title)') AS title, c.accession
    FROM borrowing l
    JOIN members m USING (member_id)
    LEFT JOIN books b USING (book_id)
    LEFT JOIN book_copies c USING (copy_id)
    WHERE l.return_date IS NULL AND l.voided_at IS NULL AND l.due_date IS NOT NULL
      AND m.active = 1
"""


def deliver_overdue_escalations(path=None, today=None, deliver=send_email):
    today = today or date.today()
    with closing(connect_db(path)) as conn:
        rules = conn.execute(
            "SELECT * FROM overdue_escalation_rules WHERE enabled = 1 ORDER BY min_days_overdue, rule_id"
        ).fetchall()
        loans = conn.execute(OPEN_OVERDUE_LOANS).fetchall()
        sent = failed = 0
        for rule in rules:
            for loan in loans:
                overdue_days = (today - date.fromisoformat(loan["due_date"])).days
                if overdue_days < rule["min_days_overdue"]:
                    continue
                if rule["repeat_days"]:
                    period = (overdue_days - rule["min_days_overdue"]) // rule["repeat_days"]
                elif overdue_days != rule["min_days_overdue"]:
                    continue
                else:
                    period = 0
                with conn:
                    claim = conn.execute("""
                        INSERT INTO overdue_escalation_deliveries
                            (rule_id, borrow_id, period, recipient_email, status)
                        SELECT ?, ?, ?, ?, 'sending'
                        WHERE EXISTS (
                            SELECT 1 FROM borrowing
                            WHERE borrow_id = ? AND return_date IS NULL AND voided_at IS NULL
                        )
                        ON CONFLICT(rule_id, borrow_id, period) DO UPDATE SET
                            status = 'sending', recipient_email = excluded.recipient_email,
                            updated_at = CURRENT_TIMESTAMP, attempts = overdue_escalation_deliveries.attempts + 1
                        WHERE overdue_escalation_deliveries.status = 'failed'
                          AND overdue_escalation_deliveries.attempts < 3
                          AND overdue_escalation_deliveries.updated_at <= datetime('now', '-1 hour')
                    """, (
                        rule["rule_id"], loan["borrow_id"], period, rule["recipient_email"], loan["borrow_id"],
                    ))
                if not claim.rowcount:
                    continue
                subject = f"Overdue escalation: {rule['name']}"
                body = (
                    f"{rule['name']}\n\n"
                    f"{loan['name']} has kept {loan['title']} past its due date.\n"
                    f"Due date: {loan['due_date']}\n"
                    f"Days overdue: {overdue_days}\n"
                    f"Loan ID: {loan['borrow_id']}\n"
                    f"Copy: {loan['accession'] or 'Not assigned'}\n"
                )
                error = ""
                try:
                    deliver(rule["recipient_email"], subject, body)
                except DELIVERY_ERRORS as exc:
                    error = str(exc)[:500]
                    failed += 1
                    status = "failed"
                else:
                    sent += 1
                    status = "sent"
                with conn:
                    conn.execute(
                        "UPDATE overdue_escalation_deliveries SET status = ?, error = ?, updated_at = CURRENT_TIMESTAMP WHERE rule_id = ? AND borrow_id = ? AND period = ?",
                        (status, error, rule["rule_id"], loan["borrow_id"], period),
                    )
                    conn.execute(
                        """INSERT INTO notification_delivery_log
                           (kind, channel, recipient, subject, status, attempt, error, record_kind, record_id)
                           VALUES ('overdue_escalation', 'email', ?, ?, ?, 1, ?, 'borrow', ?)""",
                        (rule["recipient_email"], subject, status, error, loan["borrow_id"]),
                    )
    return sent, failed
