"""One-time member email verification tokens."""

import hashlib
from secrets import token_urlsafe


def _token_hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_member_email_token(conn, member_id, email):
    token = token_urlsafe(32)
    conn.execute(
        """INSERT INTO member_email_verifications (token_hash, member_id, email, expires_at)
           VALUES (?, ?, ?, datetime('now', '+24 hours'))""",
        (_token_hash(token), member_id, email),
    )
    return token


def verify_member_email(conn, token):
    row = conn.execute(
        """SELECT v.member_id FROM member_email_verifications v
           JOIN members m ON m.member_id = v.member_id AND m.email = v.email
           WHERE v.token_hash = ? AND v.used_at IS NULL AND v.expires_at > CURRENT_TIMESTAMP""",
        (_token_hash(token),),
    ).fetchone()
    if row is None:
        return None
    changed = conn.execute(
        """UPDATE member_email_verifications SET used_at = CURRENT_TIMESTAMP
           WHERE token_hash = ? AND used_at IS NULL""",
        (_token_hash(token),),
    )
    if not changed.rowcount:
        return None
    conn.execute(
        "UPDATE members SET email_verified_at = CURRENT_TIMESTAMP WHERE member_id = ?",
        (row["member_id"],),
    )
    return row["member_id"]
