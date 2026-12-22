"""Validation and persistence helpers for the staff task inbox."""

from datetime import datetime


TASK_PRIORITIES = ("low", "normal", "high", "urgent")
TASK_STATUSES = ("open", "in_progress", "completed", "dismissed")


def parse_due_at(value):
    value = (value or "").strip()
    if not value:
        return None
    try:
        return datetime.fromisoformat(value).isoformat(timespec="minutes")
    except ValueError as exc:
        raise ValueError("Choose a valid task due date and time.") from exc


def create_task(conn, *, title, description, priority, assigned_staff_id, created_by, due_at):
    title = (title or "").strip()
    description = (description or "").strip()
    priority = (priority or "normal").strip()
    if not 2 <= len(title) <= 160:
        raise ValueError("Enter a task title of 2 to 160 characters.")
    if len(description) > 2000:
        raise ValueError("Task details must contain at most 2,000 characters.")
    if priority not in TASK_PRIORITIES:
        raise ValueError("Choose a valid task priority.")
    due_at = parse_due_at(due_at)
    if assigned_staff_id is not None:
        assigned = conn.execute(
            "SELECT 1 FROM users WHERE user_id = ? AND active = 1", (assigned_staff_id,)
        ).fetchone()
        if assigned is None:
            raise ValueError("Choose an active staff member.")
    return conn.execute(
        """INSERT INTO staff_tasks
           (title, description, priority, assigned_staff_id, created_by, due_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (title, description, priority, assigned_staff_id, created_by, due_at),
    ).lastrowid


def update_status(conn, task_id, status, actor_id):
    if status not in TASK_STATUSES:
        raise ValueError("Choose a valid task status.")
    completed_at = "CURRENT_TIMESTAMP" if status == "completed" else "NULL"
    completed_by = actor_id if status == "completed" else None
    changed = conn.execute(
        f"""UPDATE staff_tasks
            SET status = ?, updated_at = CURRENT_TIMESTAMP,
                completed_at = {completed_at}, completed_by = ?
            WHERE task_id = ?""",
        (status, completed_by, task_id),
    )
    if not changed.rowcount:
        raise LookupError("Task not found.")


def claim_task(conn, task_id, staff_id):
    changed = conn.execute(
        """UPDATE staff_tasks
           SET assigned_staff_id = ?, updated_at = CURRENT_TIMESTAMP
           WHERE task_id = ? AND assigned_staff_id IS NULL AND status IN ('open', 'in_progress')""",
        (staff_id, task_id),
    )
    if not changed.rowcount:
        raise LookupError("This task is no longer available to claim.")


def assign_task(conn, task_id, assigned_staff_id):
    if assigned_staff_id is not None:
        assigned = conn.execute(
            "SELECT 1 FROM users WHERE user_id = ? AND active = 1", (assigned_staff_id,)
        ).fetchone()
        if assigned is None:
            raise ValueError("Choose an active staff member.")
    changed = conn.execute(
        """UPDATE staff_tasks
           SET assigned_staff_id = ?, updated_at = CURRENT_TIMESTAMP
           WHERE task_id = ?""",
        (assigned_staff_id, task_id),
    )
    if not changed.rowcount:
        raise LookupError("Task not found.")
