"""Duplicate catalog detection and transactional title merges."""

import json
import re
import unicodedata


class CatalogMergeError(ValueError):
    """Raised when a requested catalog merge is not safe to perform."""


def normalize_isbn(value):
    return re.sub(r"[^0-9x]", "", str(value or "").casefold())


def normalize_text(value):
    normalized = unicodedata.normalize("NFKD", str(value or "")).casefold()
    return " ".join(re.findall(r"\w+", normalized, flags=re.UNICODE))


def duplicate_key(book):
    isbn = normalize_isbn(book.get("isbn"))
    if isbn:
        return "isbn", isbn
    return "title-author", f"{normalize_text(book.get('title'))}|{normalize_text(book.get('author'))}"


def duplicate_label(kind, value):
    return f"ISBN {value}" if kind == "isbn" else "Title and author match"


def _book(conn, book_id):
    row = conn.execute(
        """SELECT book_id, title, author, isbn, subject, cover_url, available_copies
           FROM books WHERE book_id = ?""", (book_id,)
    ).fetchone()
    return dict(row) if row else None


def _book_summary(conn, row):
    book = dict(row)
    book["copy_count"] = conn.execute(
        "SELECT COUNT(*) FROM book_copies WHERE book_id = ?", (book["book_id"],)
    ).fetchone()[0]
    book["open_loan_count"] = conn.execute(
        """SELECT COUNT(*) FROM borrowing
           WHERE book_id = ? AND return_date IS NULL AND COALESCE(voided_at, '') = ''""",
        (book["book_id"],),
    ).fetchone()[0]
    book["reservation_count"] = conn.execute(
        """SELECT COUNT(*) FROM reservations
           WHERE book_id = ? AND status IN ('waiting', 'ready')""",
        (book["book_id"],),
    ).fetchone()[0]
    return book


def find_duplicate_groups(conn):
    rows = conn.execute(
        """SELECT book_id, title, author, isbn, subject, cover_url, available_copies
           FROM books ORDER BY title COLLATE NOCASE, author COLLATE NOCASE, book_id"""
    ).fetchall()
    grouped = {}
    for row in rows:
        kind, value = duplicate_key(dict(row))
        if not value:
            continue
        group = grouped.setdefault((kind, value), {"kind": kind, "value": value, "books": []})
        group["books"].append(_book_summary(conn, row))

    groups = [group for group in grouped.values() if len(group["books"]) > 1]
    for group in groups:
        group["label"] = duplicate_label(group["kind"], group["value"])
    return sorted(groups, key=lambda group: (group["label"].casefold(), group["value"]))


def merge_catalog_records(conn, source_id, target_id, merged_by, reason):
    """Move all linked records to ``target_id`` and delete ``source_id``."""
    if source_id == target_id:
        raise CatalogMergeError("Choose two different catalog records.")
    if not 1 <= len(reason.strip()) <= 500:
        raise CatalogMergeError("Enter a merge reason of 1 to 500 characters.")

    source = _book(conn, source_id)
    target = _book(conn, target_id)
    if source is None or target is None:
        raise CatalogMergeError("One of the catalog records no longer exists.")
    if duplicate_key(source) != duplicate_key(target):
        raise CatalogMergeError("These catalog records are not duplicate candidates.")

    source_snapshot = json.dumps(source, sort_keys=True, default=str)
    target_snapshot = json.dumps(target, sort_keys=True, default=str)

    # Preserve useful metadata on the canonical record without overwriting it.
    metadata = {
        field: target[field] or source[field]
        for field in ("isbn", "subject", "cover_url")
    }
    if any(metadata[field] != target[field] for field in metadata):
        conn.execute(
            "UPDATE books SET isbn = ?, subject = ?, cover_url = ? WHERE book_id = ?",
            (metadata["isbn"], metadata["subject"], metadata["cover_url"], target_id),
        )

    # A member may have a live reservation for both duplicate records. Keep the
    # canonical reservation and cancel only the redundant source reservation.
    source_reservations = conn.execute(
        """SELECT reservation_id, member_id FROM reservations
           WHERE book_id = ? ORDER BY reservation_id""", (source_id,)
    ).fetchall()
    for reservation in source_reservations:
        conflict = conn.execute(
            """SELECT reservation_id FROM reservations
               WHERE book_id = ? AND member_id = ? AND status IN ('waiting', 'ready')""",
            (target_id, reservation["member_id"]),
        ).fetchone()
        if conflict:
            conn.execute(
                """UPDATE reservations SET status = 'cancelled', copy_id = NULL,
                       expires_at = NULL, notice_status = 'pending', notice_attempts = 0,
                       notice_at = NULL WHERE reservation_id = ?""",
                (reservation["reservation_id"],),
            )
        conn.execute(
            "UPDATE reservations SET book_id = ? WHERE reservation_id = ?",
            (target_id, reservation["reservation_id"]),
        )

    moved = conn.execute("UPDATE book_copies SET book_id = ? WHERE book_id = ?", (target_id, source_id))
    copies_moved = moved.rowcount
    conn.execute("UPDATE borrowing SET book_id = ? WHERE book_id = ?", (target_id, source_id))
    conn.execute("UPDATE acquisitions SET book_id = ? WHERE book_id = ?", (target_id, source_id))

    conn.execute(
        """INSERT INTO catalog_merge_history
           (source_book_id, target_book_id, source_snapshot, target_snapshot,
            copies_moved, merged_by, reason)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (source_id, target_id, source_snapshot, target_snapshot, copies_moved, merged_by, reason.strip()),
    )
    conn.execute("DELETE FROM books WHERE book_id = ?", (source_id,))
    conn.execute(
        """UPDATE books SET available_copies = (
               SELECT COUNT(*) FROM book_copies
               WHERE book_id = books.book_id AND status = 'available'
           ) WHERE book_id = ?""", (target_id,)
    )
    return copies_moved
