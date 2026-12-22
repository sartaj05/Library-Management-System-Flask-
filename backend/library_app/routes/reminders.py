import sqlite3
from contextlib import closing
from datetime import date
from string import Formatter

from flask import Blueprint, current_app, g, redirect, render_template, request, url_for

from ..database import connect_db
from ..services.campaigns import create_campaign as create_campaign_record, recent_campaigns
from ..services.escalations import deliver_overdue_escalations
from ..services.mailer import send_email
from ..services.messaging import send_message
from ..services.notifications import TEMPLATES, send_notification, send_text_notification
from .reservations import deliver_ready_holds
from .staff import admin_required

reminders = Blueprint("reminders", __name__)

TEMPLATE_FIELDS = {
    "due_soon": ("name", "title", "due_date"),
    "overdue": ("name", "title", "due_date"),
    "hold_ready": ("name", "title", "branch", "expires_at", "accession"),
    "test": (),
}

TEMPLATE_DESCRIPTIONS = {
    "due_soon": "Sent when a loan is approaching its due date.",
    "overdue": "Sent when a loan passes its due date.",
    "hold_ready": "Sent when a reserved book is ready for pickup.",
    "test": "Used by the test email action on the overdue page.",
}

OPEN_LOANS = """
    SELECT l.borrow_id, l.due_date, m.name, m.email, m.phone, m.class_name, m.department,
           COALESCE(b.title, '(Archived title)') AS title, c.accession,
           COALESCE(np.email_due_soon, 1) AS email_due_soon,
           COALESCE(np.email_overdue, 1) AS email_overdue,
           COALESCE(np.sms_enabled, 0) AS sms_enabled,
           COALESCE(np.whatsapp_enabled, 0) AS whatsapp_enabled
    FROM borrowing l JOIN members m USING (member_id)
    LEFT JOIN books b USING (book_id)
    LEFT JOIN book_copies c USING (copy_id)
    LEFT JOIN member_notification_preferences np USING (member_id)
    WHERE l.return_date IS NULL AND l.voided_at IS NULL AND l.due_date IS NOT NULL
"""


def settings(conn):
    return conn.execute("SELECT * FROM reminder_settings WHERE settings_id = 1").fetchone()


def _validate_template(value, allowed_fields):
    """Reject unknown fields and formatting expressions before storing a template."""
    fields = set(allowed_fields)
    for _, field_name, format_spec, conversion in Formatter().parse(value):
        if field_name is None:
            continue
        if field_name not in fields or format_spec or conversion:
            return False
    try:
        value.format(**{field: "sample" for field in fields})
    except (KeyError, ValueError, IndexError):
        return False
    return True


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
        logs = conn.execute(
            "SELECT * FROM notification_delivery_log ORDER BY created_at DESC, log_id DESC LIMIT 20"
        ).fetchall()
    return render_template("overdue.html", loans=loans, rules=rules, deliveries=deliveries, logs=logs,
                           invalid=request.args.get("invalid") == "1", test_sent=request.args.get("test") == "1")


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
    for row in conn.execute(OPEN_LOANS + " AND (m.email <> '' OR m.phone <> '') AND m.active = 1"):
        days = (date.fromisoformat(row["due_date"]) - today).days
        if 0 <= days <= lead:
            if not row["email_due_soon"]:
                continue
            kind, period = "Due soon", 0
        elif days < 0 and repeat:
            if not row["email_overdue"]:
                continue
            kind, period = "Overdue", (-days - 1) // repeat
        else:
            continue
        if not row["email"] and not (row["phone"] and (row["sms_enabled"] or row["whatsapp_enabled"])):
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
                        AND l.voided_at IS NULL AND m.active = 1 AND (m.email = ? OR m.phone = ?)
                    )
                    ON CONFLICT(notice_key) DO UPDATE SET status = 'sending',
                        updated_at = CURRENT_TIMESTAMP, attempts = attempts + 1
                    WHERE reminder_deliveries.status = 'failed' AND reminder_deliveries.attempts < 3
                        AND reminder_deliveries.updated_at <= datetime('now', '-1 hour')
                """, (key, row["borrow_id"], kind, row["borrow_id"], row["due_date"], row["email"], row["phone"]))
            if not claim.rowcount:
                continue
            notification_kind = "overdue" if kind == "Overdue" else "due_soon"
            outcomes = []
            if row["email"]:
                outcomes.append(send_notification(
                    conn, notification_kind, row["email"], dict(row), deliver, "reminder", row["borrow_id"]
                ))
            for channel, enabled in (("sms", row["sms_enabled"]), ("whatsapp", row["whatsapp_enabled"])):
                if row["phone"] and enabled:
                    outcomes.append(send_text_notification(
                        conn, notification_kind, row["phone"], dict(row),
                        lambda recipient, body, selected=channel: send_message(recipient, body, selected),
                        "reminder", row["borrow_id"], channel,
                    ))
            delivered = bool(outcomes) and all(outcomes)
            status = "sent" if delivered else "failed"
            if delivered:
                sent += 1
            else:
                failed += 1
            with conn:
                conn.execute(
                    "UPDATE reminder_deliveries SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE notice_key = ?",
                    (status, key),
                )
    deliver_overdue_escalations(path, today, deliver)
    return sent, failed


@reminders.post("/overdue/test-email")
@admin_required
def test_email():
    recipient = request.form.get("email", "").strip()
    if not recipient or "@" not in recipient:
        return redirect(url_for("reminders.queue", test="0"))
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        delivered = send_notification(conn, "test", recipient, {}, send_email, "test", None, retries=1)
    return redirect(url_for("reminders.queue", test="1" if delivered else "0"))


@reminders.post("/overdue/test-message")
@admin_required
def test_message():
    recipient = request.form.get("phone", "").strip()
    channel = request.form.get("channel", "sms")
    if channel not in ("sms", "whatsapp") or not recipient:
        return redirect(url_for("reminders.queue", test_message="0"))
    try:
        with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
            delivered = send_text_notification(
                conn, "test", recipient, {},
                lambda target, body: send_message(target, body, channel), "test", None, channel, retries=1,
            )
    except (OSError, ValueError):
        delivered = False
    return redirect(url_for("reminders.queue", test_message="1" if delivered else "0"))


@reminders.get("/overdue/templates")
@admin_required
def templates():
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        rows = conn.execute(
            "SELECT * FROM notification_templates ORDER BY CASE kind WHEN 'due_soon' THEN 1 WHEN 'overdue' THEN 2 WHEN 'hold_ready' THEN 3 WHEN 'test' THEN 4 ELSE 5 END, kind"
        ).fetchall()
    template_rows = {row["kind"]: row for row in rows}
    return render_template(
        "notification-templates.html",
        templates=template_rows,
        template_fields=TEMPLATE_FIELDS,
        template_descriptions=TEMPLATE_DESCRIPTIONS,
        saved=request.args.get("saved") == "1",
        invalid=request.args.get("invalid") == "1",
    )


@reminders.post("/overdue/templates/<kind>")
@admin_required
def update_template(kind):
    if kind not in TEMPLATES:
        return redirect(url_for("reminders.templates", invalid="1"))
    subject = request.form.get("subject", "").strip()[:200]
    body = request.form.get("body", "").strip()[:4000]
    if not subject or not body:
        return redirect(url_for("reminders.templates", invalid="1"))
    allowed_fields = TEMPLATE_FIELDS.get(kind, ())
    if not _validate_template(subject, allowed_fields) or not _validate_template(body, allowed_fields):
        return redirect(url_for("reminders.templates", invalid="1"))
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        conn.execute(
            "UPDATE notification_templates SET subject_template = ?, body_template = ?, updated_at = CURRENT_TIMESTAMP WHERE kind = ?",
            (subject, body, kind),
        )
    return redirect(url_for("reminders.templates", saved="1"))


@reminders.get("/campaigns")
@admin_required
def campaigns():
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        records = recent_campaigns(conn)
    return render_template(
        "notification-campaigns.html",
        campaigns=records,
        created=request.args.get("created") == "1",
        invalid=request.args.get("invalid") == "1",
        error=request.args.get("error", ""),
    )


@reminders.post("/campaigns")
@admin_required
def create_campaign_route():
    try:
        with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
            campaign_id = create_campaign_record(
                conn,
                request.form.get("name"),
                request.form.get("channel"),
                request.form.get("message"),
                request.form.get("audience_type", "all"),
                request.form.get("audience_value"),
                g.staff["user_id"],
                deliver=send_message,
            )
    except ValueError as exc:
        return redirect(url_for("reminders.campaigns", invalid=1, error=str(exc)))
    return redirect(url_for("reminders.campaigns", created=1, campaign_id=campaign_id))


@reminders.get("/overdue/escalations")
@admin_required
def escalation_rules():
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        rules = conn.execute("""
            SELECT r.*, u.username AS creator
            FROM overdue_escalation_rules r
            LEFT JOIN users u ON u.user_id = r.created_by
            ORDER BY r.enabled DESC, r.min_days_overdue, r.rule_id
        """).fetchall()
        deliveries = conn.execute("""
            SELECT d.*, r.name AS rule_name, l.due_date, m.name AS member_name
            FROM overdue_escalation_deliveries d
            JOIN overdue_escalation_rules r USING (rule_id)
            JOIN borrowing l USING (borrow_id)
            JOIN members m USING (member_id)
            ORDER BY d.updated_at DESC, d.escalation_id DESC
            LIMIT 30
        """).fetchall()
    return render_template(
        "overdue-escalations.html",
        rules=rules,
        deliveries=deliveries,
        created=request.args.get("created") == "1",
        invalid=request.args.get("invalid") == "1",
        error=request.args.get("error", ""),
    )


@reminders.post("/overdue/escalations")
@admin_required
def create_escalation_rule():
    name = request.form.get("name", "").strip()
    email = request.form.get("recipient_email", "").strip().lower()
    try:
        min_days = int(request.form.get("min_days_overdue", ""))
        repeat_days = int(request.form.get("repeat_days", ""))
    except (TypeError, ValueError):
        min_days = repeat_days = -1
    if not 1 <= len(name) <= 100 or "@" not in email or not 1 <= min_days <= 365 or not 0 <= repeat_days <= 365:
        return redirect(url_for("reminders.escalation_rules", invalid=1, error="Enter a valid name, email, and day range."))
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        conn.execute(
            """INSERT INTO overdue_escalation_rules
               (name, min_days_overdue, repeat_days, recipient_email, created_by)
               VALUES (?, ?, ?, ?, ?)""",
            (name, min_days, repeat_days, email, g.staff["user_id"]),
        )
    return redirect(url_for("reminders.escalation_rules", created=1))


@reminders.post("/overdue/escalations/<int:rule_id>/toggle")
@admin_required
def toggle_escalation_rule(rule_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        changed = conn.execute(
            "UPDATE overdue_escalation_rules SET enabled = CASE enabled WHEN 1 THEN 0 ELSE 1 END, updated_at = CURRENT_TIMESTAMP WHERE rule_id = ?",
            (rule_id,),
        )
    if not changed.rowcount:
        return redirect(url_for("reminders.escalation_rules", invalid=1, error="Escalation rule not found."))
    return redirect(url_for("reminders.escalation_rules"))
