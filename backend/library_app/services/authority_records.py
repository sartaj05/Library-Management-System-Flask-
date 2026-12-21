"""Controlled author and subject headings for catalog records."""

AUTHORITY_KINDS = ("author", "subject")
MAX_HEADING_LENGTH = 254
MAX_DESCRIPTION_LENGTH = 1000


class AuthorityError(ValueError):
    """Raised when an authority record cannot be created or changed."""


def normalize_heading(value):
    return " ".join(str(value or "").strip().split()).casefold()


def validate_heading(kind, heading, description=""):
    heading = " ".join(str(heading or "").strip().split())
    description = str(description or "").strip()
    if kind not in AUTHORITY_KINDS:
        raise AuthorityError("Choose author or subject as the authority type.")
    if not 1 <= len(heading) <= MAX_HEADING_LENGTH:
        raise AuthorityError("Enter an authority heading of 1 to 254 characters.")
    if len(description) > MAX_DESCRIPTION_LENGTH:
        raise AuthorityError("Authority descriptions must be 1,000 characters or fewer.")
    return heading, description, normalize_heading(heading)


def get_authority(conn, authority_id, kind=None, active_only=False):
    conditions = ["authority_id = ?"]
    params = [authority_id]
    if kind is not None:
        conditions.append("kind = ?")
        params.append(kind)
    if active_only:
        conditions.append("active = 1")
    row = conn.execute(
        "SELECT * FROM authority_records WHERE " + " AND ".join(conditions), params
    ).fetchone()
    return dict(row) if row else None


def ensure_authority(conn, kind, heading, created_by=None):
    heading, _, normalized = validate_heading(kind, heading)
    existing = conn.execute(
        "SELECT authority_id, heading FROM authority_records WHERE kind = ? AND normalized_heading = ?",
        (kind, normalized),
    ).fetchone()
    if existing:
        return existing["authority_id"], existing["heading"]
    authority_id = conn.execute(
        """INSERT INTO authority_records (kind, heading, normalized_heading, created_by)
           VALUES (?, ?, ?, ?)""", (kind, heading, normalized, created_by)
    ).lastrowid
    return authority_id, heading


def resolve_authority(conn, kind, authority_id, fallback_heading, created_by=None):
    if authority_id not in (None, ""):
        try:
            authority_id = int(authority_id)
        except (TypeError, ValueError) as exc:
            raise AuthorityError("Choose a valid authority record.") from exc
        record = get_authority(conn, authority_id, kind, active_only=True)
        if record is None:
            raise AuthorityError("Choose an active authority record.")
        return record["authority_id"], record["heading"]
    heading = str(fallback_heading or "").strip()
    if not heading:
        return None, ""
    return ensure_authority(conn, kind, heading, created_by)


def list_authorities(conn, kind=None, active_only=False):
    conditions = []
    params = []
    if kind is not None:
        conditions.append("a.kind = ?")
        params.append(kind)
    if active_only:
        conditions.append("a.active = 1")
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    return conn.execute(
        """SELECT a.*, COUNT(b.book_id) AS book_count
           FROM authority_records a
           LEFT JOIN books b ON (a.kind = 'author' AND b.author_authority_id = a.authority_id)
                              OR (a.kind = 'subject' AND b.subject_authority_id = a.authority_id)"""
        + where
        + " GROUP BY a.authority_id ORDER BY a.kind, a.heading COLLATE NOCASE",
        params,
    ).fetchall()


def update_authority(conn, authority_id, heading, description):
    record = get_authority(conn, authority_id)
    if record is None:
        raise AuthorityError("Authority record not found.")
    heading, description, normalized = validate_heading(record["kind"], heading, description)
    conflict = conn.execute(
        """SELECT authority_id FROM authority_records
           WHERE kind = ? AND normalized_heading = ? AND authority_id <> ?""",
        (record["kind"], normalized, authority_id),
    ).fetchone()
    if conflict:
        raise AuthorityError("Another authority record already uses this heading.")
    conn.execute(
        """UPDATE authority_records SET heading = ?, normalized_heading = ?,
           description = ?, updated_at = CURRENT_TIMESTAMP WHERE authority_id = ?""",
        (heading, normalized, description, authority_id),
    )
    column = "author" if record["kind"] == "author" else "subject"
    authority_column = "author_authority_id" if record["kind"] == "author" else "subject_authority_id"
    conn.execute(
        f"UPDATE books SET {column} = ? WHERE {authority_column} = ?",
        (heading, authority_id),
    )
    return heading
