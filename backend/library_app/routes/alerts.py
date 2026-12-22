from contextlib import closing

from flask import Blueprint, abort, current_app, g, redirect, render_template, request, url_for

from ..database import connect_db
from .staff import admin_required

alerts = Blueprint("alerts", __name__)


@alerts.get("/alerts")
@admin_required
def history():
    status = request.args.get("status", "all")
    if status not in {"all", "open", "acknowledged"}:
        abort(400, description="Unknown notification status.")

    status_clause = {
        "all": "",
        "open": " WHERE acknowledged_at IS NULL",
        "acknowledged": " WHERE acknowledged_at IS NOT NULL",
    }[status]
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        rows = conn.execute(
            f"SELECT * FROM system_alerts{status_clause} ORDER BY alert_id DESC LIMIT 100"
        ).fetchall()
        total = conn.execute("SELECT COUNT(*) FROM system_alerts").fetchone()[0]
        open_count = conn.execute(
            "SELECT COUNT(*) FROM system_alerts WHERE acknowledged_at IS NULL"
        ).fetchone()[0]
    return render_template(
        "alerts.html",
        alerts=rows,
        status=status,
        total=total,
        open_count=open_count,
    )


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
