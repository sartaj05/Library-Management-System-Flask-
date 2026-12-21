import re
import sqlite3
from contextlib import closing

from flask import Blueprint, abort, current_app, g, redirect, render_template, request, url_for

from .audit import reason_from_form, staff_event
from ..database import connect_db
from ..services.branch_access import accessible_branch_ids, can_access_branch
from .reservations import refresh_title
from .staff import admin_required

branches = Blueprint("branches", __name__)


def _current_staff_id():
    try:
        return g.staff["user_id"] if g.staff else None
    except RuntimeError:
        return None


def branch_options(conn, capability="view", staff_id=None):
    allowed = accessible_branch_ids(conn, staff_id or _current_staff_id(), capability)
    if allowed is None:
        return conn.execute("SELECT * FROM branches ORDER BY branch_id").fetchall()
    if not allowed:
        return []
    placeholders = ", ".join("?" for _ in allowed)
    return conn.execute(f"SELECT * FROM branches WHERE branch_id IN ({placeholders}) ORDER BY branch_id", tuple(sorted(allowed))).fetchall()


def owning_branch(conn, value=None, capability="edit", staff_id=None):
    if value is None or value == "":
        branch_id = 1
    else:
        if not str(value).isascii() or not str(value).isdecimal() or len(str(value)) > 18:
            raise ValueError("Choose an existing branch.")
        branch_id = int(value)
    if conn.execute("SELECT 1 FROM branches WHERE branch_id = ?", (branch_id,)).fetchone() is None:
        raise ValueError("Choose an existing branch.")
    if not can_access_branch(conn, staff_id or _current_staff_id(), branch_id, capability):
        raise ValueError("You do not have access to that branch.")
    return branch_id


def transfer_pending(conn, copy_id):
    return conn.execute(
        "SELECT 1 FROM copy_transfers WHERE copy_id = ? AND state = 'in_transit'", (copy_id,)
    ).fetchone() is not None


@branches.get("/branches")
def overview():
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        allowed = accessible_branch_ids(conn, _current_staff_id(), "view")
        if allowed is None:
            locations = conn.execute("""
                SELECT br.*, COUNT(c.copy_id) AS copies FROM branches br
                LEFT JOIN book_copies c ON c.branch_id = br.branch_id
                GROUP BY br.branch_id ORDER BY br.name
            """).fetchall()
        elif allowed:
            placeholders = ", ".join("?" for _ in allowed)
            locations = conn.execute(f"""
                SELECT br.*, COUNT(c.copy_id) AS copies FROM branches br
                LEFT JOIN book_copies c ON c.branch_id = br.branch_id
                WHERE br.branch_id IN ({placeholders})
                GROUP BY br.branch_id ORDER BY br.name
            """, tuple(sorted(allowed))).fetchall()
        else:
            locations = []
        transfer_filter = ""
        transfer_params = ()
        if allowed is not None:
            if not allowed:
                transfers = []
            else:
                placeholders = ", ".join("?" for _ in allowed)
                transfer_filter = f"WHERE t.from_branch_id IN ({placeholders}) AND t.to_branch_id IN ({placeholders})"
                transfer_params = tuple(sorted(allowed)) * 2
        if allowed is None or allowed:
            transfers = conn.execute(f"""
            SELECT t.*, c.accession, b.title, origin.name AS origin, destination.name AS destination
            FROM copy_transfers t JOIN book_copies c USING (copy_id) JOIN books b USING (book_id)
            JOIN branches origin ON origin.branch_id = t.from_branch_id
            JOIN branches destination ON destination.branch_id = t.to_branch_id
            {transfer_filter}
            ORDER BY t.transfer_id DESC
            """, transfer_params).fetchall()
    return render_template("branches.html", locations=locations, transfers=transfers)


@branches.post("/branches")
@admin_required
def create():
    code = request.form.get("code", "").strip().upper()
    name = request.form.get("name", "").strip()
    campus = request.form.get("campus", "").strip()
    if not re.fullmatch(r"[A-Z0-9-]{1,16}", code) or not 1 <= len(name) <= 100 or len(campus) > 100:
        abort(400, "Enter a branch name and a code of up to 16 letters, digits, or hyphens.")
    try:
        with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
            branch_id = conn.execute("INSERT INTO branches (code, name, campus) VALUES (?, ?, ?)", (code, name, campus)).lastrowid
            staff_event(conn, "Branch added", "branch", branch_id, name)
    except sqlite3.IntegrityError:
        abort(409, "The branch code is already in use.")
    return redirect(url_for("branches.overview"))


@branches.post("/copies/<int:copy_id>/transfer")
def start_transfer(copy_id):
    reason = reason_from_form()
    shelf = request.form.get("destination_shelf", "").strip()
    if len(shelf) > 80:
        abort(400, "Destination shelf must contain at most 80 characters.")
    try:
        with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            destination_value = request.form.get("to_branch_id")
            if not destination_value:
                abort(400, "Choose the destination branch.")
            destination = owning_branch(conn, destination_value)
            copy = conn.execute("SELECT * FROM book_copies WHERE copy_id = ?", (copy_id,)).fetchone()
            if copy is None:
                abort(404)
            if not can_access_branch(conn, _current_staff_id(), copy["branch_id"], "edit"):
                abort(403)
            if not can_access_branch(conn, _current_staff_id(), destination, "edit"):
                abort(403)
            if copy["branch_id"] == destination or copy["status"] != "available" or transfer_pending(conn, copy_id):
                abort(409, "Choose a different branch for an available copy.")
            refresh_title(conn, copy["book_id"])
            if conn.execute("SELECT 1 FROM reservations WHERE copy_id = ? AND status = 'ready'", (copy_id,)).fetchone():
                abort(409, "Release the pickup hold before transferring this copy.")
            transfer_id = conn.execute("""
                INSERT INTO copy_transfers (copy_id, from_branch_id, to_branch_id, destination_shelf, reason, opened_by)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (copy_id, copy["branch_id"], destination, shelf, reason, g.staff["user_id"])).lastrowid
            staff_event(conn, "Copy transfer dispatched", "transfer", transfer_id, reason)
    except ValueError as exc:
        abort(400, str(exc))
    return redirect(url_for("branches.overview"))


@branches.post("/transfers/<int:transfer_id>/<action>")
def finish_transfer(transfer_id, action):
    if action not in ("received", "cancelled"):
        abort(400)
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        transfer = conn.execute("""
            SELECT t.*, c.book_id, c.status, c.branch_id FROM copy_transfers t
            JOIN book_copies c USING (copy_id) WHERE transfer_id = ?
        """, (transfer_id,)).fetchone()
        if transfer is None:
            abort(404)
        if not can_access_branch(conn, _current_staff_id(), transfer["from_branch_id"], "edit") or not can_access_branch(conn, _current_staff_id(), transfer["to_branch_id"], "edit"):
            abort(403)
        if transfer["state"] != "in_transit" or transfer["status"] != "available" or transfer["branch_id"] != transfer["from_branch_id"]:
            abort(409, "This transfer is closed or the copy's inventory record changed.")
        conn.execute("""
            UPDATE copy_transfers SET state = ?, closed_at = CURRENT_TIMESTAMP, closed_by = ?
            WHERE transfer_id = ?
        """, (action, g.staff["user_id"], transfer_id))
        if action == "received":
            conn.execute("UPDATE book_copies SET branch_id = ?, shelf = ? WHERE copy_id = ?",
                         (transfer["to_branch_id"], transfer["destination_shelf"], transfer["copy_id"]))
        refresh_title(conn, transfer["book_id"])
        staff_event(conn, f"Copy transfer {action}", "transfer", transfer_id, transfer["reason"])
    return redirect(url_for("branches.overview"))
