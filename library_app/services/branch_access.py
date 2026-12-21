"""Branch-scoped staff access checks."""


def accessible_branch_ids(conn, staff_id, capability="view"):
    """Return allowed branch IDs, or ``None`` when the staff member is unrestricted."""
    if not staff_id:
        return None
    if capability not in ("view", "edit"):
        raise ValueError("Unknown branch access capability.")
    staff = conn.execute("SELECT role FROM users WHERE user_id = ?", (staff_id,)).fetchone()
    if staff is None or staff["role"] == "admin":
        return None
    configured = conn.execute(
        "SELECT COUNT(*) FROM staff_branch_access WHERE staff_id = ?", (staff_id,)
    ).fetchone()[0]
    if not configured:
        return None
    column = "can_edit" if capability == "edit" else "can_view"
    rows = conn.execute(
        f"SELECT branch_id FROM staff_branch_access WHERE staff_id = ? AND {column} = 1",
        (staff_id,),
    ).fetchall()
    return {row["branch_id"] for row in rows}


def can_access_branch(conn, staff_id, branch_id, capability="view"):
    allowed = accessible_branch_ids(conn, staff_id, capability)
    return allowed is None or branch_id in allowed
