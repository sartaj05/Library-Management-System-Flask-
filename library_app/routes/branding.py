from contextlib import closing

from flask import Blueprint, current_app, redirect, render_template, request, url_for

from ..branding import get_branding, validate_branding
from ..database import connect_db
from .audit import staff_event
from .staff import admin_required

branding = Blueprint("branding", __name__)


@branding.route("/branding", methods=("GET", "POST"))
@admin_required
def settings():
    error = None
    current = get_branding(current_app.config["DATABASE"])
    if request.method == "POST":
        try:
            values = validate_branding(
                request.form.get("name", ""), request.form.get("logo_url", ""),
                request.form.get("primary_color", ""), request.form.get("accent_color", ""),
            )
        except ValueError as exc:
            error = str(exc)
        else:
            with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
                conn.execute("""
                    UPDATE institution_branding SET name = ?, logo_url = ?, primary_color = ?, accent_color = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE branding_id = 1
                """, (values["name"], values["logo_url"], values["primary_color"], values["accent_color"]))
                staff_event(conn, "Institution branding updated", "integration", 1, values["name"])
            return redirect(url_for("branding.settings"))
    return render_template("branding.html", branding=current, error=error), 400 if error else 200
