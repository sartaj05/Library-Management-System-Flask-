"""Detect and store sign-ins that differ from a principal's known context."""

import json


def record_suspicious_login(conn, principal_type, principal_id, user_agent, ip_address, current_session_hash):
    """Create one deduplicated alert when a sign-in changes IP or browser context."""
    if principal_type not in {"staff", "member"}:
        raise ValueError("Unsupported login principal type.")
    principal_column = "staff_id" if principal_type == "staff" else "member_id"
    user_agent = (user_agent or "")[:500]
    ip_address = (ip_address or "")[:128]
    previous = conn.execute(
        f"""SELECT
                MAX(CASE WHEN COALESCE(ip_address, '') <> ? THEN 1 ELSE 0 END) AS ip_changed,
                MAX(CASE WHEN COALESCE(user_agent, '') <> ? THEN 1 ELSE 0 END) AS device_changed
            FROM auth_sessions
            WHERE principal_type = ? AND {principal_column} = ?
              AND session_hash <> ?""",
        (ip_address, user_agent, principal_type, principal_id, current_session_hash),
    ).fetchone()
    ip_changed = bool(previous and previous["ip_changed"])
    device_changed = bool(previous and previous["device_changed"])
    if not ip_changed and not device_changed:
        return None

    reason = "new_ip_and_device" if ip_changed and device_changed else "new_ip" if ip_changed else "new_device"
    duplicate = conn.execute(
        f"""SELECT alert_id FROM suspicious_login_alerts
            WHERE principal_type = ? AND {principal_column} = ?
              AND ip_address = ? AND user_agent = ?
              AND acknowledged_at IS NULL
              AND created_at >= datetime('now', '-15 minutes')
            ORDER BY alert_id DESC LIMIT 1""",
        (principal_type, principal_id, ip_address, user_agent),
    ).fetchone()
    if duplicate:
        return duplicate["alert_id"]

    staff_id, member_id = (principal_id, None) if principal_type == "staff" else (None, principal_id)
    details = json.dumps({"ip_changed": ip_changed, "device_changed": device_changed}, sort_keys=True)
    return conn.execute(
        """INSERT INTO suspicious_login_alerts
           (principal_type, staff_id, member_id, ip_address, user_agent, reason, details)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (principal_type, staff_id, member_id, ip_address, user_agent, reason, details),
    ).lastrowid
