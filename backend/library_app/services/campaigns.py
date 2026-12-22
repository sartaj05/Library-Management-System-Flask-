"""Consent-aware SMS and WhatsApp campaign creation and delivery."""

import sqlite3

from .messaging import send_message


AUDIENCE_COLUMNS = {
    "member_type": "m.member_type",
    "class_name": "m.class_name",
    "department": "m.department",
}
CHANNEL_PREFERENCE_COLUMNS = {
    "sms": "np.sms_enabled",
    "whatsapp": "np.whatsapp_enabled",
}


def _recipients(conn, channel, audience_type, audience_value):
    preference = CHANNEL_PREFERENCE_COLUMNS[channel]
    query = f"""
        SELECT m.member_id, m.phone
        FROM members m
        LEFT JOIN member_notification_preferences np USING (member_id)
        WHERE m.active = 1 AND TRIM(m.phone) <> '' AND COALESCE({preference}, 0) = 1
    """
    params = []
    if audience_type != "all":
        query += f" AND {AUDIENCE_COLUMNS[audience_type]} = ?"
        params.append(audience_value)
    query += " ORDER BY m.name, m.member_id"
    return conn.execute(query, params).fetchall()


def create_campaign(conn, name, channel, message, audience_type, audience_value, created_by, deliver=send_message):
    name = (name or "").strip()
    message = (message or "").strip()
    audience_value = (audience_value or "").strip()
    if not 1 <= len(name) <= 120:
        raise ValueError("Campaign name must be 1 to 120 characters.")
    if channel not in CHANNEL_PREFERENCE_COLUMNS:
        raise ValueError("Choose SMS or WhatsApp.")
    if not 1 <= len(message) <= 1600:
        raise ValueError("Campaign messages must be 1 to 1600 characters.")
    if audience_type not in ("all", *AUDIENCE_COLUMNS):
        raise ValueError("Choose a valid audience filter.")
    if audience_type != "all" and not 1 <= len(audience_value) <= 80:
        raise ValueError("Enter an audience value for the selected filter.")
    recipients = _recipients(conn, channel, audience_type, audience_value)
    status = "sending" if recipients else "empty"
    campaign_id = conn.execute(
        """INSERT INTO notification_campaigns
           (name, channel, message, audience_type, audience_value, status, recipient_count, created_by)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (name, channel, message, audience_type, audience_value, status, len(recipients), created_by),
    ).lastrowid
    conn.executemany(
        "INSERT INTO notification_campaign_recipients (campaign_id, member_id, recipient) VALUES (?, ?, ?)",
        ((campaign_id, row["member_id"], row["phone"]) for row in recipients),
    )
    delivered = failed = 0
    for row in recipients:
        error = ""
        try:
            deliver(row["phone"], message, channel)
        except (OSError, ValueError, sqlite3.Error) as exc:
            error = str(exc)[:500]
            failed += 1
            recipient_status = "failed"
        else:
            delivered += 1
            recipient_status = "sent"
        conn.execute(
            "UPDATE notification_campaign_recipients SET status = ?, error = ?, sent_at = CURRENT_TIMESTAMP WHERE campaign_id = ? AND member_id = ?",
            (recipient_status, error, campaign_id, row["member_id"]),
        )
        conn.execute(
            """INSERT INTO notification_delivery_log
               (kind, channel, recipient, subject, status, attempt, error, record_kind, record_id)
               VALUES ('campaign', ?, ?, ?, ?, 1, ?, 'campaign', ?)""",
            (channel, row["phone"], name, recipient_status, error, campaign_id),
        )
    final_status = "empty" if not recipients else ("sent" if not failed else ("failed" if not delivered else "partial"))
    conn.execute(
        """UPDATE notification_campaigns
           SET status = ?, delivered_count = ?, failed_count = ?, sent_at = CURRENT_TIMESTAMP
           WHERE campaign_id = ?""",
        (final_status, delivered, failed, campaign_id),
    )
    return campaign_id


def recent_campaigns(conn):
    return conn.execute("""
        SELECT c.*, u.username AS creator
        FROM notification_campaigns c
        LEFT JOIN users u ON u.user_id = c.created_by
        ORDER BY c.created_at DESC, c.campaign_id DESC
        LIMIT 50
    """).fetchall()
