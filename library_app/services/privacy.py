"""Member export, retention, and irreversible anonymization operations."""

from contextlib import closing
from datetime import datetime, timezone

from ..database import connect_db


def anonymize_member(conn, member_id, actor_id=None, reason="manual"):
    member = conn.execute("SELECT member_id FROM members WHERE member_id = ?", (member_id,)).fetchone()
    if member is None:
        return False
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """UPDATE members SET name = ?, email = ?, institution_id = NULL, class_name = '',
                  section = '', department = '', expires_on = NULL, active = 0,
                  deactivated_at = COALESCE(deactivated_at, ?), anonymized_at = ?
           WHERE member_id = ?""",
        (f"Archived member #{member_id}", f"archived+{member_id}@invalid.local", now, now, member_id),
    )
    conn.execute("DELETE FROM member_credentials WHERE member_id = ?", (member_id,))
    conn.execute("DELETE FROM institutional_identities WHERE member_id = ?", (member_id,))
    conn.execute("UPDATE reservations SET status = 'cancelled' WHERE member_id = ? AND status IN ('waiting', 'ready')", (member_id,))
    conn.execute(
        "INSERT INTO member_privacy_actions (member_id, staff_id, action, reason) VALUES (?, ?, 'anonymized', ?)",
        (member_id, actor_id, reason[:200]),
    )
    return True


def anonymize_inactive_members(path=None, retention_days=1095, actor_id=None):
    if retention_days < 1:
        raise ValueError("Member retention must be at least one day.")
    with closing(connect_db(path)) as conn, conn:
        if getattr(conn, "backend", "sqlite") == "postgres":
            rows = conn.execute(
                """SELECT member_id FROM members WHERE active = 0 AND anonymized_at IS NULL
                   AND deactivated_at IS NOT NULL
                   AND deactivated_at <= CURRENT_TIMESTAMP - (? * INTERVAL '1 day')""",
                (retention_days,),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT member_id FROM members WHERE active = 0 AND anonymized_at IS NULL
                   AND deactivated_at IS NOT NULL
                   AND deactivated_at <= datetime('now', ?)""",
                (f"-{retention_days} days",),
            ).fetchall()
        for row in rows:
            anonymize_member(conn, row["member_id"], actor_id, "retention policy")
    return len(rows)

