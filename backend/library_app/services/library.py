"""Business operations for core library workflows."""

from ..routes.catalog import insert_copy
from ..routes.circulation import CirculationError, check_in, check_out
from ..routes.reservations import refresh_title
from .authority_records import resolve_authority


def create_book(conn, title, author, copies, isbn, subject, branch_id, *,
                author_authority_id=None, subject_authority_id=None, created_by=None):
    """Create a catalog title and its initial physical copies atomically."""
    author_authority_id, author = resolve_authority(
        conn, "author", author_authority_id, author, created_by
    )
    subject_authority_id, subject = resolve_authority(
        conn, "subject", subject_authority_id, subject, created_by
    )
    if conn.execute(
        "SELECT 1 FROM books WHERE title = ? COLLATE NOCASE AND author = ? COLLATE NOCASE",
        (title, author),
    ).fetchone():
        raise ValueError("This title and author are already in the catalog.")
    book_id = conn.execute(
        """INSERT INTO books
           (title, author, available_copies, isbn, subject, author_authority_id, subject_authority_id)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (title, author, copies, isbn, subject, author_authority_id, subject_authority_id),
    ).lastrowid
    for number in range(1, copies + 1):
        initial = f"BOOK-{book_id}-{number:03d}"
        accession = initial
        suffix = 1
        while conn.execute("SELECT 1 FROM book_copies WHERE accession = ?", (accession,)).fetchone():
            accession = f"{initial}-{suffix}"
            suffix += 1
        insert_copy(conn, book_id, accession, "", branch_id)
    return book_id


def withdraw_book(conn, book_id):
    """Withdraw all copies for a title when no loan or transfer is active."""
    if conn.execute("""
        SELECT 1 FROM book_copies c LEFT JOIN copy_transfers t
            ON t.copy_id = c.copy_id AND t.state = 'in_transit'
        WHERE c.book_id = ? AND (c.status = 'loaned' OR t.transfer_id IS NOT NULL)
    """, (book_id,)).fetchone():
        return False
    conn.execute("UPDATE book_copies SET status = 'withdrawn' WHERE book_id = ?", (book_id,))
    refresh_title(conn, book_id)
    return True


def checkout_book(conn, member, copy, *, staff_id=None):
    return check_out(conn, member, copy, staff_id=staff_id)


def return_book(conn, loan):
    return check_in(conn, loan)


__all__ = ["CirculationError", "checkout_book", "create_book", "return_book", "withdraw_book"]
