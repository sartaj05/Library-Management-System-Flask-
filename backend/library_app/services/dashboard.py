"""Staff dashboard widget definitions and persistence helpers."""


WIDGETS = (
    ("summary", "Library summary", "Live totals for books, members, loans, and returns."),
    ("quick_actions", "Quick actions", "Shortcuts for common circulation and catalog tasks."),
    ("attention", "Needs attention", "Overdue loans, due-soon items, and reservation demand."),
    ("activity", "Recent activity", "The latest circulation events recorded by the library."),
)


def ensure_dashboard_widgets(conn, staff_id):
    existing = conn.execute(
        "SELECT widget_key FROM staff_dashboard_widgets WHERE staff_id = ?", (staff_id,)
    ).fetchall()
    existing_keys = {row["widget_key"] for row in existing}
    for position, (key, _, _) in enumerate(WIDGETS):
        if key not in existing_keys:
            conn.execute(
                "INSERT INTO staff_dashboard_widgets (staff_id, widget_key, position, visible) VALUES (?, ?, ?, 1)",
                (staff_id, key, position),
            )
    return conn.execute(
        """SELECT widget_key, position, visible
           FROM staff_dashboard_widgets WHERE staff_id = ?
           ORDER BY visible DESC, position, widget_key""",
        (staff_id,),
    ).fetchall()
