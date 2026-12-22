"""Administrator controls for institution workspace registration."""

import re
import sqlite3
from contextlib import closing

from flask import Blueprint, abort, current_app, redirect, render_template, request, url_for

from ..database import connect_db
from .audit import staff_event
from .staff import admin_required

tenants = Blueprint("tenants", __name__)
TENANT_CODE = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}$")


@tenants.get("/staff/institutions")
@admin_required
def management():
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        institutions = conn.execute(
            "SELECT * FROM institutions ORDER BY active DESC, name"
        ).fetchall()
    return render_template("institutions.html", institutions=institutions)


@tenants.post("/staff/institutions")
@admin_required
def create():
    code = request.form.get("code", "").strip().lower()
    name = request.form.get("name", "").strip()
    locale = request.form.get("locale", "en")
    timezone = request.form.get("timezone", "UTC").strip()
    if not TENANT_CODE.fullmatch(code):
        abort(400, "Use 2 to 32 lowercase letters, numbers, or hyphens for the institution code.")
    if not 1 <= len(name) <= 120:
        abort(400, "Enter an institution name of 1 to 120 characters.")
    if locale not in ("en", "hi", "es") or not 1 <= len(timezone) <= 64:
        abort(400, "Choose a supported locale and timezone.")
    try:
        with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
            institution_id = conn.execute(
                """INSERT INTO institutions (code, name, locale, timezone, active)
                   VALUES (?, ?, ?, ?, 0)""",
                (code, name, locale, timezone),
            ).lastrowid
            staff_event(conn, "Institution workspace created", "institution", institution_id, code)
    except sqlite3.IntegrityError:
        abort(409, "An institution with that code already exists.")
    return redirect(url_for("tenants.management"))


@tenants.post("/staff/institutions/<int:institution_id>/toggle")
@admin_required
def toggle(institution_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        institution = conn.execute(
            "SELECT * FROM institutions WHERE institution_id = ?", (institution_id,)
        ).fetchone()
        if institution is None:
            abort(404)
        if institution["active"]:
            active_count = conn.execute(
                "SELECT COUNT(*) FROM institutions WHERE active = 1"
            ).fetchone()[0]
            if active_count <= 1:
                abort(409, "Keep at least one institution workspace active.")
        active = 0 if institution["active"] else 1
        conn.execute(
            "UPDATE institutions SET active = ?, updated_at = CURRENT_TIMESTAMP WHERE institution_id = ?",
            (active, institution_id),
        )
        staff_event(
            conn, "Institution workspace status changed", "institution", institution_id,
            f"{'activated' if active else 'deactivated'} {institution['code']}",
        )
    return redirect(url_for("tenants.management"))
