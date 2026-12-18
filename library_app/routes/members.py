import sqlite3
from contextlib import closing
from datetime import date

from flask import Blueprint, abort, current_app, jsonify, redirect, render_template, request, url_for

from werkzeug.security import generate_password_hash

from ..database import connect_db
from .staff import admin_required

members = Blueprint("member_profiles", __name__)
MEMBER_TYPES = ("general", "student", "staff")
MEMBER_FIELDS = ("name", "email", "member_type", "institution_id", "class_name", "section", "department", "expires_on")


def save_member(conn, values, member_id=None):
    name, email, member_type, institution_id, class_name, section, department, expires_on = (
        (values.get(field) or "").strip() for field in MEMBER_FIELDS
    )
    email = email.lower()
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

    fields = (name, email, member_type, institution_id or None, class_name, section, department, expires_on or None)
    try:
        if member_id is None:
            return conn.execute("""
                INSERT INTO members (name, email, member_type, institution_id, class_name, section, department, expires_on)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, fields).lastrowid
        conn.execute("""
            UPDATE members SET name = ?, email = ?, member_type = ?, institution_id = ?,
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
        changed = conn.execute("UPDATE members SET active = ? WHERE member_id = ?", (active, member_id))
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
        changed = conn.execute("UPDATE members SET active = 0 WHERE member_id = ?", (member_id,))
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
