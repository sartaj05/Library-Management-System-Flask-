"""Read and write queries shared by the core library endpoints."""


def list_books(conn):
    return conn.execute("""
        SELECT b.book_id AS id, b.title, b.author,
               COUNT(CASE WHEN c.status = 'available' AND r.reservation_id IS NULL AND t.transfer_id IS NULL THEN 1 END) AS availableCopies,
               COUNT(CASE WHEN c.status <> 'withdrawn' THEN 1 END) AS totalCopies
        FROM books b LEFT JOIN book_copies c ON c.book_id = b.book_id
        LEFT JOIN reservations r ON r.copy_id = c.copy_id AND r.status = 'ready' AND r.expires_at > CURRENT_TIMESTAMP
        LEFT JOIN copy_transfers t ON t.copy_id = c.copy_id AND t.state = 'in_transit'
        GROUP BY b.book_id ORDER BY b.title, b.author
    """).fetchall()


def open_borrowing_history(conn):
    return conn.execute("""
        SELECT borrowing.*, book_copies.accession FROM borrowing
        LEFT JOIN book_copies USING (copy_id)
        WHERE borrowing.return_date IS NULL AND borrowing.voided_at IS NULL
        ORDER BY borrow_id DESC
    """).fetchall()


def borrowing_history(conn):
    return conn.execute("""
        SELECT borrow_id, member_id, book_id, borrow_date, return_date, voided_at
        FROM borrowing
        ORDER BY borrow_date DESC
    """).fetchall()


def monthly_borrowing_stats(conn):
    query = """
        SELECT strftime('%Y-%m', borrow_date) AS month, COUNT(*) AS count
        FROM borrowing WHERE voided_at IS NULL GROUP BY month ORDER BY month
    """
    if getattr(conn, "backend", "sqlite") == "postgres":
        query = """
            SELECT TO_CHAR(CAST(borrow_date AS TIMESTAMP), 'YYYY-MM') AS month, COUNT(*) AS count
            FROM borrowing WHERE voided_at IS NULL GROUP BY month ORDER BY month
        """
    return conn.execute(query).fetchall()


def library_stats(conn):
    return {
        "total_books": conn.execute("SELECT COUNT(*) AS count FROM books").fetchone()["count"],
        "total_members": conn.execute("SELECT COUNT(*) AS count FROM members").fetchone()["count"],
        "borrowed_books": conn.execute(
            "SELECT COUNT(*) AS count FROM borrowing WHERE return_date IS NULL AND voided_at IS NULL"
        ).fetchone()["count"],
        "returned_books": conn.execute(
            "SELECT COUNT(*) AS count FROM borrowing WHERE return_date IS NOT NULL"
        ).fetchone()["count"],
    }


def fee_history(conn):
    return conn.execute("""
        SELECT f.*, charge_cents / 100.0 AS fees, waived_at IS NOT NULL AS waived
        FROM fine_balances f ORDER BY f.date DESC
    """).fetchall()


def schema_version(conn):
    return conn.execute("PRAGMA user_version").fetchone()[0]
