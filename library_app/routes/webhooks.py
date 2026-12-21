import json
from contextlib import closing
from secrets import token_urlsafe
from urllib.parse import urlsplit

from flask import Blueprint, abort, current_app, redirect, render_template, request, url_for

from ..database import connect_db
from .staff import admin_required

webhooks = Blueprint("webhooks", __name__)
EVENTS = ("loan.checked_out", "loan.returned", "*")


def valid_url(value):
    parts = urlsplit(value)
    return parts.scheme == "https" and bool(parts.netloc) and not parts.username and not parts.password and not parts.query and not parts.fragment


@webhooks.route("/webhooks", methods=("GET", "POST"))
@admin_required
def settings():
    error = None
    created_secret = None
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        if request.method == "POST":
            url = request.form.get("url", "").strip()
            selected = [value for value in request.form.getlist("events") if value in EVENTS]
            if not valid_url(url):
                error = "Webhook URL must be HTTPS without credentials, query strings, or fragments."
            elif not selected:
                error = "Choose at least one event."
            else:
                created_secret = request.form.get("secret", "").strip() or token_urlsafe(32)
                conn.execute(
                    "INSERT INTO webhook_subscriptions (url, secret, events) VALUES (?, ?, ?)",
                    (url, created_secret, json.dumps(sorted(set(selected)))),
                )
                conn.commit()
        rows = conn.execute("SELECT * FROM webhook_subscriptions ORDER BY subscription_id DESC").fetchall()
        deliveries = conn.execute("SELECT * FROM webhook_deliveries ORDER BY delivery_id DESC LIMIT 20").fetchall()
    return render_template("webhooks.html", subscriptions=rows, deliveries=deliveries, events=EVENTS,
                           error=error, created_secret=created_secret), 400 if error else 200


@webhooks.post("/webhooks/<int:subscription_id>/toggle")
@admin_required
def toggle(subscription_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        changed = conn.execute("UPDATE webhook_subscriptions SET active = CASE active WHEN 1 THEN 0 ELSE 1 END WHERE subscription_id = ?", (subscription_id,))
        if not changed.rowcount:
            abort(404)
    return redirect(url_for("webhooks.settings"))
