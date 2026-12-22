"""Shared staff task inbox and assignment workflow."""

from contextlib import closing

from flask import Blueprint, abort, current_app, g, redirect, render_template, request, url_for

from ..database import connect_db
from ..services.tasks import TASK_PRIORITIES, TASK_STATUSES, assign_task, claim_task, create_task, update_status
from .staff import admin_required


tasks = Blueprint("tasks", __name__)


def task_db():
    return connect_db(current_app.config["DATABASE"])


def _filters():
    status = request.args.get("status", "open")
    priority = request.args.get("priority", "all")
    if status not in ("all", *TASK_STATUSES):
        abort(400, "Choose a valid task status.")
    if priority not in ("all", *TASK_PRIORITIES):
        abort(400, "Choose a valid task priority.")
    return status, priority


@tasks.get("/staff/tasks")
def inbox():
    status, priority = _filters()
    conditions = ["1 = 1"]
    params = []
    if status != "all":
        conditions.append("t.status = ?")
        params.append(status)
    if priority != "all":
        conditions.append("t.priority = ?")
        params.append(priority)
    where = " AND ".join(conditions)
    with closing(task_db()) as conn:
        records = conn.execute(
            f"""SELECT t.*, assigned.username AS assigned_name, creator.username AS creator_name,
                       completer.username AS completer_name
                FROM staff_tasks t
                LEFT JOIN users assigned ON assigned.user_id = t.assigned_staff_id
                JOIN users creator ON creator.user_id = t.created_by
                LEFT JOIN users completer ON completer.user_id = t.completed_by
                WHERE {where}
                ORDER BY CASE t.priority WHEN 'urgent' THEN 0 WHEN 'high' THEN 1
                         WHEN 'normal' THEN 2 ELSE 3 END,
                         t.due_at IS NULL, t.due_at, t.created_at DESC""",
            params,
        ).fetchall()
        summary = {
            row["status"]: row["count"]
            for row in conn.execute(
                "SELECT status, COUNT(*) AS count FROM staff_tasks GROUP BY status"
            ).fetchall()
        }
        staff = []
        if g.staff["role"] == "admin":
            staff = conn.execute(
                "SELECT user_id, username FROM users WHERE active = 1 ORDER BY username COLLATE NOCASE"
            ).fetchall()
    return render_template(
        "staff-tasks.html",
        tasks=records,
        staff=staff,
        status=status,
        priority=priority,
        statuses=TASK_STATUSES,
        priorities=TASK_PRIORITIES,
        summary=summary,
        error=request.args.get("error"),
        created=request.args.get("created") == "1",
    )


@tasks.post("/staff/tasks")
def create():
    assigned_staff_id = None
    if g.staff["role"] == "admin":
        raw_assignee = request.form.get("assigned_staff_id", "").strip()
        if raw_assignee:
            try:
                assigned_staff_id = int(raw_assignee)
            except ValueError:
                return redirect(url_for("tasks.inbox", error="Choose a valid staff member."))
    else:
        assigned_staff_id = g.staff["user_id"]
    try:
        with closing(task_db()) as conn, conn:
            create_task(
                conn,
                title=request.form.get("title"),
                description=request.form.get("description"),
                priority=request.form.get("priority"),
                assigned_staff_id=assigned_staff_id,
                created_by=g.staff["user_id"],
                due_at=request.form.get("due_at"),
            )
    except ValueError as exc:
        return redirect(url_for("tasks.inbox", error=str(exc)))
    return redirect(url_for("tasks.inbox", created=1))


@tasks.post("/staff/tasks/<int:task_id>/status")
def status(task_id):
    new_status = request.form.get("status", "").strip()
    try:
        with closing(task_db()) as conn, conn:
            update_status(conn, task_id, new_status, g.staff["user_id"])
    except ValueError as exc:
        abort(400, str(exc))
    except LookupError as exc:
        abort(404, str(exc))
    return redirect(url_for("tasks.inbox"))


@tasks.post("/staff/tasks/<int:task_id>/claim")
def claim(task_id):
    try:
        with closing(task_db()) as conn, conn:
            claim_task(conn, task_id, g.staff["user_id"])
    except LookupError as exc:
        abort(409, str(exc))
    return redirect(url_for("tasks.inbox"))


@tasks.post("/staff/tasks/<int:task_id>/assign")
@admin_required
def assign(task_id):
    raw_assignee = request.form.get("assigned_staff_id", "").strip()
    try:
        assigned_staff_id = int(raw_assignee) if raw_assignee else None
    except ValueError:
        abort(400, "Choose a valid staff member.")
    try:
        with closing(task_db()) as conn, conn:
            assign_task(conn, task_id, assigned_staff_id)
    except ValueError as exc:
        abort(400, str(exc))
    except LookupError as exc:
        abort(404, str(exc))
    return redirect(url_for("tasks.inbox"))
