"""Persisted operational alerts for production review and escalation."""

import json


SEVERITIES = ("info", "warning", "critical")


def record_alert(conn, kind, severity, message, details=None):
    if severity not in SEVERITIES:
        raise ValueError("Choose info, warning, or critical alert severity.")
    return conn.execute(
        "INSERT INTO system_alerts (kind, severity, message, details) VALUES (?, ?, ?, ?)",
        (str(kind)[:80], severity, str(message)[:500], json.dumps(details or {}, sort_keys=True)[:4000]),
    ).lastrowid
