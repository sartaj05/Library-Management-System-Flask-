import csv
import json
import sqlite3
from contextlib import closing
from datetime import date
from io import StringIO

from flask import Blueprint, abort, current_app, g, jsonify, redirect, render_template, request, url_for

from werkzeug.security import generate_password_hash

from ..database import connect_db
from ..services.privacy import anonymize_member
from ..services.retention import apply_retention as run_retention, candidate_ids, get_policy, preview_retention
from .staff import admin_required

members = Blueprint("member_profiles", __name__)
MEMBER_TYPES = ("general", "student", "staff")
MEMBER_FIELDS = ("name", "email", "phone", "member_type", "institution_id", "class_name", "section", "department", "expires_on")


def save_member(conn, values, member_id=None):
    name, email, phone, member_type, institution_id, class_name, section, department, expires_on = (
        (values.get(field) or "").strip() for field in MEMBER_FIELDS
    )
    email = email.lower()
    if len(phone) > 32 or any(character not in "+0123456789 ()-" for character in phone):
        raise ValueError("Enter a phone number using digits, spaces, +, parentheses, or hyphens.")
    member_type = member_type or "general"
    if not 1 <= len(name) <= 120:
        raise ValueError("Enter a name of 1 to 120 characters.")
    if not (institution_id or email):
        raise ValueError("Enter a school or membership ID, or an email address.")
    if email and (len(email) > 254 or email.count("@") != 1 or not all(email.split("@")) or any(c.isspace() for c in email)):
        raise ValueError("Enter a valid email address.")
    if len(institution_id) > 64 or any(len(value) > 80 for value in (class_name, section, department)):
        raise ValueError("Use at most 64 characters for the ID and 80 for class, section, or department.")
    if member_type not in MEMBER_TYPES:
        raise ValueError("Choose a valid member type.")
    if expires_on:
        try:
            expires_on = date.fromisoformat(expires_on).isoformat()
        except ValueError as exc:
            raise ValueError("Use YYYY-MM-DD for membership expiry.") from exc
    if email and conn.execute(
        "SELECT 1 FROM members WHERE email = ? COLLATE NOCASE AND member_id IS NOT ?",
        (email, member_id),
    ).fetchone():
        raise ValueError("A member already uses this email address.")

    fields = (name, email, phone, member_type, institution_id or None, class_name, section, department, expires_on or None)
    try:
        if member_id is None:
            return conn.execute("""
                INSERT INTO members (name, email, phone, member_type, institution_id, class_name, section, department, expires_on)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, fields).lastrowid
        conn.execute("""
            UPDATE members SET name = ?, email = ?, phone = ?, member_type = ?, institution_id = ?,
                class_name = ?, section = ?, department = ?, expires_on = ? WHERE member_id = ?
        """, (*fields, member_id))
    except sqlite3.IntegrityError as exc:
        raise ValueError("A member already uses this school or membership ID.") from exc


def eligibility_error(member):
    if not member["active"]:
        return "This member account is inactive."
    if member["expires_on"] and member["expires_on"] < date.today().isoformat():
        return "This membership has expired."
    return None


@members.post("/addmember")
def add():
    fields = request.form.to_dict()
    fields.setdefault("name", fields.get("memberName", ""))
    fields.setdefault("email", fields.get("memberEmail", ""))
    try:
        with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            member_id = save_member(conn, fields)
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    return jsonify(message="Member added.", member_id=member_id), 201


@members.get("/members")
def listing():
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        records = conn.execute("SELECT * FROM members ORDER BY name, member_id").fetchall()
    return jsonify([dict(row) for row in records])


@members.route("/members/<int:member_id>/edit", methods=("GET", "POST"))
def edit(member_id):
    error = None
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        member = conn.execute("SELECT * FROM members WHERE member_id = ?", (member_id,)).fetchone()
        if member is None:
            abort(404)
        if request.method == "POST":
            try:
                with conn:
                    conn.execute("BEGIN IMMEDIATE")
                    save_member(conn, request.form, member_id)
            except ValueError as exc:
                error = str(exc)
            else:
                return redirect(url_for("core.register"))
        values = request.form if error else member
    return render_template("member-edit.html", member=member, values=values, error=error), 400 if error else 200


@members.post("/members/<int:member_id>/activation")
@admin_required
def activation(member_id):
    active = request.form.get("active")
    if active not in ("0", "1"):
        abort(400, "Choose active or inactive.")
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        changed = conn.execute(
            "UPDATE members SET active = ?, deactivated_at = CASE WHEN ? = '1' THEN NULL ELSE COALESCE(deactivated_at, CURRENT_TIMESTAMP) END WHERE member_id = ?",
            (active, active, member_id),
        )
        if not changed.rowcount:
            abort(404)
        if active == "0":
            conn.execute("UPDATE member_credentials SET session_version = session_version + 1 WHERE member_id = ?", (member_id,))
            conn.execute("UPDATE institutional_identities SET session_version = session_version + 1 WHERE member_id = ?", (member_id,))
    return redirect(url_for("member_profiles.edit", member_id=member_id))


@members.delete("/removemember/<int:member_id>")
@admin_required
def deactivate(member_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        changed = conn.execute(
            "UPDATE members SET active = 0, deactivated_at = COALESCE(deactivated_at, CURRENT_TIMESTAMP) WHERE member_id = ?",
            (member_id,),
        )
        if not changed.rowcount:
            return jsonify(error="Member not found."), 404
        conn.execute("UPDATE member_credentials SET session_version = session_version + 1 WHERE member_id = ?", (member_id,))
        conn.execute("UPDATE institutional_identities SET session_version = session_version + 1 WHERE member_id = ?", (member_id,))
    return jsonify(message="Member deactivated.")


@members.post("/members/<int:member_id>/portal-password")
@admin_required
def portal_password(member_id):
    password = request.form.get("password", "")
    if not 12 <= len(password) <= 256:
        abort(400, "Set a password of 12 to 256 characters.")
    password_hash = generate_password_hash(password)
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        result = conn.execute("""
            INSERT INTO member_credentials (member_id, password_hash)
            SELECT member_id, ? FROM members WHERE member_id = ? AND active = 1
            ON CONFLICT(member_id) DO UPDATE SET password_hash = excluded.password_hash,
                session_version = member_credentials.session_version + 1
        """, (password_hash, member_id))
        if not result.rowcount:
            abort(409, "Activate the member before setting a portal password.")
    return redirect(url_for("member_profiles.edit", member_id=member_id))


@members.get("/members/<int:member_id>/export")
@admin_required
def export_member(member_id):
    format_name = request.args.get("format", "json").lower()
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        member = conn.execute(
            "SELECT member_id, name, email, member_type, institution_id, class_name, section, department, expires_on, active, deactivated_at, anonymized_at FROM members WHERE member_id = ?",
            (member_id,),
        ).fetchone()
        if member is None:
            abort(404)
        loans = conn.execute(
            "SELECT borrow_id, book_id, copy_id, borrow_date, due_date, return_date, voided_at FROM borrowing WHERE member_id = ? ORDER BY borrow_id",
            (member_id,),
        ).fetchall()
        reservations = conn.execute(
            "SELECT reservation_id, book_id, copy_id, status, created_at, expires_at FROM reservations WHERE member_id = ? ORDER BY reservation_id",
            (member_id,),
        ).fetchall()
        payments = conn.execute(
            """SELECT p.payment_id, p.borrow_id, p.amount_cents, p.method, p.reference, p.paid_at
               FROM fine_payments p JOIN borrowing l USING (borrow_id) WHERE l.member_id = ? ORDER BY p.payment_id""",
            (member_id,),
        ).fetchall()
    payload = {
        "member": dict(member),
        "loans": [dict(row) for row in loans],
        "reservations": [dict(row) for row in reservations],
        "payments": [dict(row) for row in payments],
    }
    if format_name == "json":
        return current_app.response_class(
            json.dumps(payload, default=str, indent=2), mimetype="application/json",
            headers={"Content-Disposition": f"attachment; filename=member-{member_id}.json"},
        )
    if format_name != "csv":
        abort(400, "Choose json or csv export format.")
    output = StringIO(newline="")
    writer = csv.writer(output)
    for kind, rows in payload.items():
        writer.writerow([kind])
        if isinstance(rows, dict):
            writer.writerow(rows.keys())
            writer.writerow(rows.values())
        elif rows:
            writer.writerow(rows[0].keys())
            writer.writerows(row.values() for row in rows)
    return current_app.response_class(
        output.getvalue().encode("utf-8-sig"), mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename=member-{member_id}.csv"},
    )


@members.post("/members/<int:member_id>/archive")
@admin_required
def archive_member(member_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        changed = conn.execute(
            "UPDATE members SET active = 0, deactivated_at = COALESCE(deactivated_at, CURRENT_TIMESTAMP) WHERE member_id = ?",
            (member_id,),
        )
        if not changed.rowcount:
            abort(404)
        conn.execute("UPDATE member_credentials SET session_version = session_version + 1 WHERE member_id = ?", (member_id,))
        conn.execute("UPDATE institutional_identities SET session_version = session_version + 1 WHERE member_id = ?", (member_id,))
    return redirect(url_for("member_profiles.edit", member_id=member_id))


@members.post("/members/<int:member_id>/anonymize")
@admin_required
def anonymize_member_route(member_id):
    data = request.get_json(silent=True) or request.form
    if data.get("confirm") != "ANONYMIZE":
        abort(400, "Type ANONYMIZE to confirm this irreversible action.")
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        if not anonymize_member(conn, member_id, g.staff["user_id"], "manual request"):
            abort(404)
    return redirect(url_for("member_profiles.edit", member_id=member_id))


@members.post("/members/privacy/apply-retention")
@admin_required
def apply_retention():
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        policy = get_policy(conn)
        result = run_retention(conn, policy["member_inactive_days"], g.staff["user_id"])
    return jsonify(message="Member retention policy applied.", anonymized=result["anonymized_count"])


@members.route("/members/privacy/retention", methods=("GET", "POST"))
@admin_required
def retention_controls():
    message = None
    error = None
    run_result = None
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        policy = get_policy(conn)
        if request.method == "POST":
            action = request.form.get("action", "")
            if action == "save":
                try:
                    days = int(request.form.get("member_inactive_days", ""))
                except ValueError:
                    days = 0
                frequency = request.form.get("frequency", "manual")
                if not 1 <= days <= 3650 or frequency not in {"manual", "daily", "weekly"}:
                    error = "Choose 1 to 3650 inactive days and a valid run frequency."
                else:
                    conn.execute(
                        """UPDATE retention_policies
                           SET member_inactive_days = ?, enabled = ?, frequency = ?,
                               updated_at = CURRENT_TIMESTAMP, updated_by = ?
                           WHERE policy_id = 1""",
                        (days, int(request.form.get("enabled") == "on"), frequency, g.staff["user_id"]),
                    )
                    message = "Retention policy saved."
            elif action == "preview":
                run_result = preview_retention(conn, policy["member_inactive_days"], g.staff["user_id"])
                message = f"Preview complete: {run_result['candidate_count']} member(s) match the policy."
            elif action == "apply":
                if request.form.get("confirmation") != "APPLY RETENTION":
                    error = "Type APPLY RETENTION to confirm this irreversible operation."
                elif not policy["enabled"]:
                    error = "Enable the retention policy before applying it."
                else:
                    run_result = run_retention(conn, policy["member_inactive_days"], g.staff["user_id"])
                    message = f"Retention applied: {run_result['anonymized_count']} member(s) anonymized."
            else:
                error = "Choose a valid retention action."
        policy = get_policy(conn)
        candidate_count = len(candidate_ids(conn, policy["member_inactive_days"]))
        runs = conn.execute(
            """SELECT r.*, u.username AS actor_name FROM retention_runs r
               LEFT JOIN users u ON u.user_id = r.actor_id
               ORDER BY r.started_at DESC, r.run_id DESC LIMIT 20"""
        ).fetchall()
    return render_template("retention-controls.html", policy=policy, candidate_count=candidate_count,
                           runs=runs, message=message, error=error, run_result=run_result)


@members.get("/members/privacy/deletion-requests")
@admin_required
def deletion_requests():
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        requests = conn.execute("""
            SELECT r.*, m.name, m.email, m.member_type, m.active, m.anonymized_at,
                   u.username AS reviewer
            FROM member_deletion_requests r
            JOIN members m USING (member_id)
            LEFT JOIN users u ON u.user_id = r.reviewed_by
            ORDER BY CASE r.status WHEN 'pending' THEN 0 ELSE 1 END, r.requested_at DESC
        """).fetchall()
    return render_template("member-deletion-requests.html", requests=requests)


@members.post("/members/privacy/deletion-requests/<int:request_id>/<action>")
@admin_required
def review_deletion_request(request_id, action):
    if action not in ("approve", "reject"):
        abort(400)
    review_note = request.form.get("review_note", "").strip()
    if len(review_note) > 500:
        abort(400, "Keep the review note under 500 characters.")
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        deletion = conn.execute(
            "SELECT * FROM member_deletion_requests WHERE request_id = ? AND status = 'pending'",
            (request_id,),
        ).fetchone()
        if deletion is None:
            abort(404)
        if action == "approve":
            if not anonymize_member(conn, deletion["member_id"], g.staff["user_id"], "member self-service deletion"):
                abort(404)
            conn.execute(
                """UPDATE member_deletion_requests
                   SET status = 'completed', reviewed_by = ?, reviewed_at = CURRENT_TIMESTAMP,
                       review_note = ?, completed_at = CURRENT_TIMESTAMP
                   WHERE request_id = ?""",
                (g.staff["user_id"], review_note, request_id),
            )
            result = "approved and anonymized"
        else:
            conn.execute(
                """UPDATE member_deletion_requests
                   SET status = 'rejected', reviewed_by = ?, reviewed_at = CURRENT_TIMESTAMP, review_note = ?
                   WHERE request_id = ?""",
                (g.staff["user_id"], review_note, request_id),
            )
            result = "rejected"
        from .audit import staff_event
        staff_event(conn, "Member deletion request reviewed", "privacy", request_id, result)
    return redirect(url_for("member_profiles.deletion_requests"))
