"""Notification templates, delivery retries, and an auditable email log."""

import smtplib


TEMPLATES = {
    "due_soon": (
        "Library reminder - due soon",
        "Hello {name},\n\nYour loan for {title} is due on {due_date}.",
    ),
    "overdue": (
        "Library reminder - overdue",
        "Hello {name},\n\nYour loan for {title} was due on {due_date}.",
    ),
    "hold_ready": (
        "Library hold ready for pickup",
        "Hello {name},\n\n{title} is ready for pickup at {branch} until {expires_at} UTC.\nPickup copy: {accession}. Please collect it at the library service desk.",
    ),
    "test": (
        "Library notification test",
        "This is a test email from the Library Management System.",
    ),
}

DELIVERY_ERRORS = (OSError, smtplib.SMTPException, TimeoutError, ValueError)


def render_notification(conn, kind, context):
    fallback = TEMPLATES.get(kind)
    if fallback is None:
        raise ValueError("Unknown notification template.")
    row = conn.execute(
        "SELECT subject_template, body_template FROM notification_templates WHERE kind = ?", (kind,)
    ).fetchone()
    subject, body = (row["subject_template"], row["body_template"]) if row else fallback
    return subject.format(**context), body.format(**context)


def _send(conn, kind, recipient, context, deliver, record_kind, record_id, retries=3, channel="email", text_mode=False):
    subject, body = render_notification(conn, kind, context)
    content = f"{subject}\n\n{body}" if text_mode else body
    for attempt in range(1, retries + 1):
        try:
            deliver(recipient, content) if text_mode else deliver(recipient, subject, body)
        except DELIVERY_ERRORS as exc:
            conn.execute(
                """INSERT INTO notification_delivery_log
                   (kind, channel, recipient, subject, status, attempt, error, record_kind, record_id)
                   VALUES (?, ?, ?, ?, 'failed', ?, ?, ?, ?)""",
                (kind, channel, recipient, subject, attempt, str(exc)[:500], record_kind, record_id),
            )
            if attempt == retries:
                return False
        else:
            conn.execute(
                """INSERT INTO notification_delivery_log
                   (kind, channel, recipient, subject, status, attempt, error, record_kind, record_id)
                   VALUES (?, ?, ?, ?, 'sent', ?, '', ?, ?)""",
                (kind, channel, recipient, subject, attempt, record_kind, record_id),
            )
            return True
    return False


def send_notification(conn, kind, recipient, context, deliver, record_kind, record_id, retries=3):
    return _send(conn, kind, recipient, context, deliver, record_kind, record_id, retries, "email")


def send_text_notification(conn, kind, recipient, context, deliver, record_kind, record_id, channel, retries=3):
    return _send(conn, kind, recipient, context, deliver, record_kind, record_id, retries, channel, True)

