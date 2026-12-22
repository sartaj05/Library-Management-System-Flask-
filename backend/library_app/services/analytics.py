"""Higher-level circulation metrics used by the staff analytics dashboard."""

from datetime import date, datetime


def _day(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
    except ValueError:
        return date.fromisoformat(str(value)[:10])


def advanced_circulation_metrics(conn):
    today = date.today()
    rows = conn.execute(
        "SELECT borrow_date, due_date, return_date FROM borrowing WHERE voided_at IS NULL"
    ).fetchall()
    returned = [row for row in rows if row["return_date"]]
    late_returns = sum(
        1 for row in returned
        if _day(row["due_date"]) and _day(row["return_date"]) > _day(row["due_date"])
    )
    durations = [
        (_day(row["return_date"]) - _day(row["borrow_date"])).days
        for row in returned if _day(row["borrow_date"]) and _day(row["return_date"])
    ]
    total_copies = conn.execute(
        "SELECT COUNT(*) FROM book_copies WHERE status <> 'withdrawn'"
    ).fetchone()[0]
    open_loans = len(rows) - len(returned)
    branches = conn.execute(
        """SELECT COALESCE(br.name, 'Unassigned') AS label, COUNT(*) AS count
           FROM borrowing l LEFT JOIN branches br ON br.branch_id = l.checkout_branch_id
           WHERE l.voided_at IS NULL GROUP BY label ORDER BY count DESC, label"""
    ).fetchall()
    member_types = conn.execute(
        """SELECT COALESCE(m.member_type, 'Unknown') AS label, COUNT(*) AS count
           FROM borrowing l LEFT JOIN members m ON m.member_id = l.member_id
           WHERE l.voided_at IS NULL GROUP BY label ORDER BY count DESC, label"""
    ).fetchall()
    overdue_days = "CAST(CURRENT_DATE - CAST(l.due_date AS DATE) AS INTEGER)" if getattr(conn, "backend", "sqlite") == "postgres" else "CAST(julianday('now') - julianday(l.due_date) AS INTEGER)"
    overdue_today = "CURRENT_DATE" if getattr(conn, "backend", "sqlite") == "postgres" else "date('now')"
    overdue_members = conn.execute(
        f"""SELECT m.name, b.title, l.due_date, {overdue_days} AS days_overdue
            FROM borrowing l JOIN members m USING (member_id) JOIN books b USING (book_id)
            WHERE l.return_date IS NULL AND l.voided_at IS NULL AND l.due_date < {overdue_today}
            ORDER BY days_overdue DESC, l.borrow_id DESC LIMIT 8"""
    ).fetchall()
    return {
        "loan_duration_days_avg": round(sum(durations) / len(durations), 1) if durations else 0,
        "late_return_rate": round(late_returns / len(returned) * 100, 1) if returned else 0,
        "return_rate": round(len(returned) / len(rows) * 100, 1) if rows else 0,
        "copy_utilization": round(open_loans / total_copies * 100, 1) if total_copies else 0,
        "branch_circulation": [dict(row) for row in branches],
        "member_type_circulation": [dict(row) for row in member_types],
        "overdue_members": [dict(row) for row in overdue_members],
        "as_of": today.isoformat(),
    }
