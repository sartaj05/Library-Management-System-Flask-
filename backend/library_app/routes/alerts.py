from contextlib import closing

from flask import Blueprint, abort, current_app, g, redirect, render_template, url_for

from ..database import connect_db
from .staff import admin_required

alerts = Blueprint("alerts", __name__)


@alerts.get("/alerts")
@admin_required
def history():
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        rows = conn.execute("SELECT * FROM system_alerts ORDER BY alert_id DESC LIMIT 100").fetchall()
    return render_template("alerts.html", alerts=rows)


@alerts.post("/alerts/<int:alert_id>/acknowledge")
@admin_required
def acknowledge(alert_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        changed = conn.execute(
            "UPDATE system_alerts SET acknowledged_at = CURRENT_TIMESTAMP, acknowledged_by = ? WHERE alert_id = ?",
            (g.staff["user_id"], alert_id),
        )
        if not changed.rowcount:
            abort(404)
    return redirect(url_for("alerts.history"))
