import argparse
import smtplib
import time
from collections import defaultdict, deque
from contextlib import closing
from datetime import date

from flask import Blueprint, current_app, render_template

from ..database import connect_db
from ..services.mailer import send_email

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
            SELECT r.*, b.title, m.name, m.institution_id, c.accession, br.name AS branch FROM reservations r
            JOIN books b USING (book_id) JOIN members m USING (member_id) JOIN branches br ON br.branch_id = r.branch_id
            LEFT JOIN book_copies c USING (copy_id)
            WHERE r.status IN ('waiting', 'ready') ORDER BY r.book_id, r.reservation_id
        """).fetchall()
    return render_template("reservations.html", reservations=rows)


def deliver_ready_holds(path=None, deliver=send_email):
    with closing(connect_db(path)) as conn:
        with conn:
            refresh_waitlists(conn)
        notices = conn.execute("""
            SELECT r.reservation_id, r.ready_cycle, r.expires_at, b.title, m.name, m.email, br.name AS branch
            FROM reservations r JOIN books b USING (book_id) JOIN members m USING (member_id)
            JOIN branches br ON br.branch_id = r.branch_id
            WHERE r.status = 'ready' AND m.email <> '' AND r.notice_attempts < 3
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
            try:
                deliver(row["email"], "Library hold ready for pickup",
                        f"Hello {row['name']},\n\n{row['title']} is ready for pickup at {row['branch']} until {row['expires_at']} UTC.")
            except (OSError, smtplib.SMTPException, ValueError):
                status = "failed"
                failed += 1
            else:
                status = "sent"
                sent += 1
            with conn:
                conn.execute("""
                    UPDATE reservations SET notice_status = ?, notice_at = CURRENT_TIMESTAMP
                    WHERE reservation_id = ? AND ready_cycle = ?
                """, (status, *key))
    return sent, failed


def main():
    parser = argparse.ArgumentParser(description="Expire holds and assign the next available copies.")
    parser.add_argument("--interval-minutes", type=int, choices=range(1, 1441), metavar="1?1440")
    args = parser.parse_args()
    while True:
        with closing(connect_db()) as conn, conn:
            refresh_waitlists(conn)
        if not args.interval_minutes:
            break
        time.sleep(args.interval_minutes * 60)


if __name__ == "__main__":
    main()
