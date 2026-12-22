"""Previewable, auditable member data-retention operations."""

from .privacy import anonymize_member


def get_policy(conn):
    return conn.execute("SELECT * FROM retention_policies WHERE policy_id = 1").fetchone()


def candidate_ids(conn, retention_days):
    if getattr(conn, "backend", "sqlite") == "postgres":
        rows = conn.execute(
            """SELECT member_id FROM members
               WHERE active = 0 AND anonymized_at IS NULL AND deactivated_at IS NOT NULL
                 AND deactivated_at <= CURRENT_TIMESTAMP - (? * INTERVAL '1 day')""", (retention_days,)
        ).fetchall()
    else:
        rows = conn.execute(
            """SELECT member_id FROM members
               WHERE active = 0 AND anonymized_at IS NULL AND deactivated_at IS NOT NULL
                 AND deactivated_at <= datetime('now', ?)""", (f"-{retention_days} days",)
        ).fetchall()
    return [row["member_id"] for row in rows]


def preview_retention(conn, retention_days, actor_id=None):
    ids = candidate_ids(conn, retention_days)
    run_id = conn.execute(
        """INSERT INTO retention_runs
           (policy_id, mode, retention_days, candidate_count, completed_at, actor_id)
           VALUES (1, 'preview', ?, ?, CURRENT_TIMESTAMP, ?)""",
        (retention_days, len(ids), actor_id),
    ).lastrowid
    return {"run_id": run_id, "candidate_count": len(ids), "anonymized_count": 0}


def apply_retention(conn, retention_days, actor_id=None):
    ids = candidate_ids(conn, retention_days)
    for member_id in ids:
        anonymize_member(conn, member_id, actor_id, "retention policy")
    run_id = conn.execute(
        """INSERT INTO retention_runs
           (policy_id, mode, retention_days, candidate_count, anonymized_count, completed_at, actor_id)
           VALUES (1, 'apply', ?, ?, ?, CURRENT_TIMESTAMP, ?)""",
        (retention_days, len(ids), len(ids), actor_id),
    ).lastrowid
    conn.execute("UPDATE retention_policies SET last_run_at = CURRENT_TIMESTAMP WHERE policy_id = 1")
    return {"run_id": run_id, "candidate_count": len(ids), "anonymized_count": len(ids)}
