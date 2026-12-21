"""Transactional webhook event fan-out."""

import json


def publish_event(conn, event_type, payload):
    body = json.dumps({"type": event_type, "data": payload}, separators=(",", ":"), sort_keys=True)
    subscriptions = conn.execute("SELECT subscription_id, events FROM webhook_subscriptions WHERE active = 1").fetchall()
    for subscription in subscriptions:
        try:
            events = json.loads(subscription["events"])
        except (TypeError, ValueError):
            continue
        if "*" not in events and event_type not in events:
            continue
        conn.execute(
            "INSERT INTO webhook_deliveries (subscription_id, event_type, payload) VALUES (?, ?, ?)",
            (subscription["subscription_id"], event_type, body),
        )
