"""Server-side browser session registry and revocation helpers."""

from hashlib import sha256
from secrets import token_urlsafe


def session_hash(token):
    return sha256((token or "").encode("utf-8")).hexdigest()


def issue_session(conn, principal_type, principal_id, session_version, user_agent, ip_address):
    token = token_urlsafe(32)
    values = {
        "staff": (principal_id, None),
        "member": (None, principal_id),
    }
    staff_id, member_id = values[principal_type]
    conn.execute(
        """INSERT INTO auth_sessions
           (session_hash, principal_type, staff_id, member_id, session_version, user_agent, ip_address)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (session_hash(token), principal_type, staff_id, member_id, session_version,
         (user_agent or "")[:500], (ip_address or "")[:80]),
    )
    return token


def validate_session(conn, token, principal_type, principal_id):
    digest = session_hash(token)
    column = "staff_id" if principal_type == "staff" else "member_id"
    table = "users" if principal_type == "staff" else "member_credentials"
    principal_column = "user_id" if principal_type == "staff" else "member_id"
    row = conn.execute(
        f"SELECT * FROM auth_sessions WHERE session_hash = ? AND principal_type = ? AND {column} = ? AND revoked_at IS NULL",
        (digest, principal_type, principal_id),
    ).fetchone()
    current = conn.execute(
        f"SELECT session_version FROM {table} WHERE {principal_column} = ?", (principal_id,)
    ).fetchone()
    if row is None or current is None or row["session_version"] != current["session_version"]:
        if row is not None:
            conn.execute("UPDATE auth_sessions SET revoked_at = CURRENT_TIMESTAMP WHERE session_hash = ?", (digest,))
        return False
    conn.execute("UPDATE auth_sessions SET last_seen_at = CURRENT_TIMESTAMP WHERE session_hash = ?", (digest,))
    return True


def revoke_session(conn, token_or_hash, principal_type, principal_id):
    digest = token_or_hash if len(token_or_hash or "") == 64 else session_hash(token_or_hash)
    column = "staff_id" if principal_type == "staff" else "member_id"
    changed = conn.execute(
        f"UPDATE auth_sessions SET revoked_at = CURRENT_TIMESTAMP WHERE session_hash = ? AND principal_type = ? AND {column} = ? AND revoked_at IS NULL",
        (digest, principal_type, principal_id),
    )
    return bool(changed.rowcount)
