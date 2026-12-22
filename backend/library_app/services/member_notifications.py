"""Persisted in-app notifications for the member portal."""


def _add(conn, member_id, kind, title, message, target_url, source_key):
    conn.execute(
        """INSERT OR IGNORE INTO member_notifications
           (member_id, kind, title, message, target_url, source_key)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (member_id, kind, title, message, target_url, source_key),
    )


def sync_member_notifications(conn, member_id):
    """Create inbox entries for current member events without duplicating them."""
    overdue = conn.execute(
        """
        SELECT l.borrow_id, COALESCE(b.title, 'your borrowed item') AS title, l.due_date
        FROM borrowing l LEFT JOIN books b USING (book_id)
        WHERE l.member_id = ? AND l.return_date IS NULL AND l.voided_at IS NULL
          AND l.due_date IS NOT NULL AND l.due_date < date('now')
        ORDER BY l.borrow_id DESC
        """,
        (member_id,),
    ).fetchall()
    for row in overdue:
        _add(
            conn,
            member_id,
            "overdue",
            "Loan overdue",
            f"{row['title']} was due on {row['due_date']}. Please return it or contact the library.",
            "/member",
            f"loan-overdue:{row['borrow_id']}",
        )

    ready = conn.execute(
        """
        SELECT r.reservation_id, r.ready_cycle, b.title, c.accession, br.name AS branch, r.expires_at
        FROM reservations r JOIN books b USING (book_id) JOIN branches br USING (branch_id)
        LEFT JOIN book_copies c ON c.copy_id = r.copy_id
        WHERE r.member_id = ? AND r.status = 'ready'
        ORDER BY r.reservation_id DESC
        """,
        (member_id,),
    ).fetchall()
    for row in ready:
        expiry = f" Pick it up by {row['expires_at']}." if row["expires_at"] else ""
        _add(
            conn,
            member_id,
            "reservation",
            "Reservation ready for pickup",
            f"{row['title']} is ready at {row['branch']}. Collect copy {row['accession'] or 'at the service desk'}.{expiry}",
            f"/member/reservations?focus={row['reservation_id']}",
            f"reservation-ready:{row['reservation_id']}:{row['ready_cycle']}",
        )

    fines = conn.execute(
        """
        SELECT f.borrow_id, f.balance_cents, COALESCE(b.title, 'a library loan') AS title
        FROM fine_balances f JOIN borrowing l USING (borrow_id) LEFT JOIN books b USING (book_id)
        WHERE l.member_id = ? AND f.balance_cents > 0
        ORDER BY f.borrow_id DESC
        """,
        (member_id,),
    ).fetchall()
    for row in fines:
        _add(
            conn,
            member_id,
            "fine",
            "Outstanding fine",
            f"An outstanding balance of {row['balance_cents'] / 100:.2f} is attached to {row['title']}.",
            "/member",
            f"fine:{row['borrow_id']}",
        )
