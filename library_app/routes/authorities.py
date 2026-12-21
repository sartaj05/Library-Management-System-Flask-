"""Staff administration for controlled catalog authority records."""

import sqlite3
from contextlib import closing

from flask import Blueprint, abort, current_app, g, redirect, render_template, request, url_for

from ..database import connect_db
from ..services.authority_records import AuthorityError, list_authorities, update_authority, validate_heading
from .audit import staff_event
from .staff import admin_required

authority = Blueprint("authority", __name__, url_prefix="/catalog")


def _page(error=None, status=200):
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        records = list_authorities(conn)
    return render_template("authorities.html", records=records, error=error), status


@authority.route("/authorities", methods=("GET", "POST"))
@admin_required
def records():
    if request.method == "POST":
        kind = request.form.get("kind", "")
        try:
            heading, description, normalized = validate_heading(
                kind, request.form.get("heading", ""), request.form.get("description", "")
            )
            with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
                authority_id = conn.execute(
                    """INSERT INTO authority_records
                       (kind, heading, normalized_heading, description, created_by)
                       VALUES (?, ?, ?, ?, ?)""",
                    (kind, heading, normalized, description, g.staff["user_id"]),
                ).lastrowid
                staff_event(conn, "Authority record created", "authority", authority_id, f"{kind}: {heading}")
            return redirect(url_for("authority.records"))
        except AuthorityError as exc:
            return _page(str(exc), 400)
        except sqlite3.IntegrityError:
            return _page("Another authority record already uses this heading.", 409)
    return _page()


@authority.post("/authorities/<int:authority_id>")
@admin_required
def edit(authority_id):
    try:
        with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            heading = update_authority(
                conn, authority_id, request.form.get("heading", ""), request.form.get("description", "")
            )
            staff_event(conn, "Authority record updated", "authority", authority_id, heading)
    except AuthorityError as exc:
        return _page(str(exc), 400)
    except sqlite3.IntegrityError:
        return _page("The authority record could not be updated.", 409)
    return redirect(url_for("authority.records"))
