from collections import defaultdict, deque
from contextlib import closing
from datetime import date

from flask import Blueprint, current_app, render_template

from ..database import connect_db
from ..services.mailer import send_email
from ..services.calendar import reservation_calendar
from ..services.notifications import send_notification

holds = Blueprint("holds", __name__)
PICKUP_DAYS = 2


def refresh_title(conn, book_id):
    """Expire holds and allocate free copies in request order inside a write transaction."""
    conn.execute("""
        UPDATE reservations SET status = 'expired'
        WHERE book_id = ? AND status = 'ready' AND expires_at <= CURRENT_TIMESTAMP
    """, (book_id,))
    conn.execute("""
        UPDATE reservations SET status = 'cancelled'
        WHERE book_id = ? AND status IN ('waiting', 'ready') AND (
            NOT EXISTS (SELECT 1 FROM members m WHERE m.member_id = reservations.member_id
                AND m.active = 1 AND (m.expires_on IS NULL OR m.expires_on >= ?))
            OR NOT EXISTS (SELECT 1 FROM book_copies c WHERE c.book_id = reservations.book_id
                AND c.branch_id = reservations.branch_id AND c.status <> 'withdrawn')
        )
    """, (book_id, date.today().isoformat()))
    conn.execute("""
        UPDATE reservations SET status = 'waiting', copy_id = NULL, expires_at = NULL
        WHERE book_id = ? AND status = 'ready' AND NOT EXISTS (
            SELECT 1 FROM book_copies c WHERE c.copy_id = reservations.copy_id AND c.status = 'available'
        )
    """, (book_id,))
    queue = conn.execute("""
        SELECT reservation_id, branch_id FROM reservations
        WHERE book_id = ? AND status = 'waiting' ORDER BY reservation_id
    """, (book_id,)).fetchall()
    inventory = conn.execute("""
        SELECT c.copy_id, c.branch_id FROM book_copies c
        WHERE c.book_id = ? AND c.status = 'available' AND NOT EXISTS (
            SELECT 1 FROM reservations r WHERE r.copy_id = c.copy_id AND r.status = 'ready'
        ) AND NOT EXISTS (SELECT 1 FROM copy_transfers t WHERE t.copy_id = c.copy_id AND t.state = 'in_transit')
        ORDER BY c.copy_id
    """, (book_id,)).fetchall()
    per_branch = defaultdict(deque)
    for copy in inventory:
        per_branch[copy["branch_id"]].append(copy)
    for reader in queue:
        copies = per_branch[reader["branch_id"]]
        if not copies:
            continue
        copy = copies.popleft()
        conn.execute("""
            UPDATE reservations SET status = 'ready', copy_id = ?, expires_at = datetime('now', ?),
                ready_cycle = ready_cycle + 1, notice_status = 'pending', notice_attempts = 0, notice_at = NULL
            WHERE reservation_id = ?
        """, (copy["copy_id"], f"+{PICKUP_DAYS} days", reader["reservation_id"]))


def refresh_waitlists(conn):
    conn.execute("BEGIN IMMEDIATE")
    for row in conn.execute("""
        SELECT DISTINCT book_id FROM reservations WHERE status IN ('waiting', 'ready')
    """).fetchall():
        refresh_title(conn, row["book_id"])


@holds.get("/reservations")
def desk():
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        refresh_waitlists(conn)
        rows = conn.execute("""
            SELECT r.*, b.title, m.name, m.institution_id, c.accession, br.name AS branch,
                   CASE WHEN r.status = 'waiting' THEN (
                       SELECT COUNT(*) FROM reservations ahead
                       WHERE ahead.book_id = r.book_id AND ahead.branch_id = r.branch_id
                         AND ahead.status = 'waiting' AND ahead.reservation_id <= r.reservation_id
                   ) ELSE NULL END AS queue_position
            FROM reservations r
            JOIN books b USING (book_id) JOIN members m USING (member_id) JOIN branches br ON br.branch_id = r.branch_id
            LEFT JOIN book_copies c USING (copy_id)
            WHERE r.status IN ('waiting', 'ready') ORDER BY r.book_id, r.reservation_id
        """).fetchall()
    return render_template("reservations.html", reservations=rows)


@holds.get("/reservations/calendar.ics")
def calendar_feed():
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        refresh_waitlists(conn)
        rows = conn.execute("""
            SELECT r.reservation_id, r.expires_at, b.title, c.accession, br.name AS branch
            FROM reservations r
            JOIN books b USING (book_id)
            JOIN branches br ON br.branch_id = r.branch_id
            LEFT JOIN book_copies c USING (copy_id)
            WHERE r.status = 'ready' AND r.expires_at > CURRENT_TIMESTAMP
            ORDER BY r.expires_at, r.reservation_id
        """).fetchall()
    return current_app.response_class(
        reservation_calendar(rows, "Library reservation pickup queue"),
        mimetype="text/calendar",
        headers={"Content-Disposition": "attachment; filename=library-reservations.ics"},
    )


def deliver_ready_holds(path=None, deliver=send_email):
    with closing(connect_db(path)) as conn:
        with conn:
            refresh_waitlists(conn)
        notices = conn.execute("""
            SELECT r.reservation_id, r.ready_cycle, r.expires_at, b.title, m.name, m.email, c.accession, br.name AS branch
            FROM reservations r JOIN books b USING (book_id) JOIN members m USING (member_id)
            JOIN branches br ON br.branch_id = r.branch_id
            LEFT JOIN book_copies c ON c.copy_id = r.copy_id
            LEFT JOIN member_notification_preferences np USING (member_id)
            WHERE r.status = 'ready' AND m.email <> '' AND COALESCE(np.email_hold_ready, 1) = 1 AND r.notice_attempts < 3
            AND (r.notice_status = 'pending' OR (r.notice_status = 'failed' AND r.notice_at <= datetime('now', '-1 hour')))
        """).fetchall()
        sent = failed = 0
        for row in notices:
            key = row["reservation_id"], row["ready_cycle"]
            with conn:
                claim = conn.execute("""
                    UPDATE reservations SET notice_status = 'sending',
                        notice_attempts = notice_attempts + 1, notice_at = CURRENT_TIMESTAMP
                    WHERE reservation_id = ? AND ready_cycle = ? AND status = 'ready' AND expires_at > CURRENT_TIMESTAMP
                    AND notice_attempts < 3 AND (notice_status = 'pending' OR
                        (notice_status = 'failed' AND notice_at <= datetime('now', '-1 hour')))
                """, key)
            if not claim.rowcount:
                continue
            delivered = send_notification(
                conn, "hold_ready", row["email"], dict(row), deliver, "reservation", row["reservation_id"]
            )
            status = "sent" if delivered else "failed"
            if delivered:
                sent += 1
            else:
                failed += 1
            with conn:
                conn.execute("""
                    UPDATE reservations SET notice_status = ?, notice_at = CURRENT_TIMESTAMP
                    WHERE reservation_id = ? AND ready_cycle = ?
                """, (status, *key))
    return sent, failed
