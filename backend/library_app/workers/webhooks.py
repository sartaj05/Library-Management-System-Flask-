"""Deliver queued webhook events with signed requests and bounded retries."""

import argparse
import hashlib
import hmac
import os
from contextlib import closing
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from ..database import connect_db


def run_webhook_deliveries(path=None, limit=20):
    sent = failed = 0
    with closing(connect_db(path)) as conn:
        for _ in range(limit):
            with conn:
                delivery = conn.execute("""
                    SELECT d.*, s.url, s.secret FROM webhook_deliveries d
                    JOIN webhook_subscriptions s USING (subscription_id)
                    WHERE d.status IN ('queued', 'failed') AND d.attempts < 5
                      AND (d.next_attempt_at IS NULL OR d.next_attempt_at <= CURRENT_TIMESTAMP)
                    ORDER BY d.delivery_id LIMIT 1
                """).fetchone()
                if not delivery:
                    break
                claimed = conn.execute(
                    "UPDATE webhook_deliveries SET status = 'sending', attempts = attempts + 1 WHERE delivery_id = ? AND status IN ('queued', 'failed')",
                    (delivery["delivery_id"],),
                )
            if not claimed.rowcount:
                continue
            attempt = delivery["attempts"] + 1
            signature = hmac.new(delivery["secret"].encode(), delivery["payload"].encode(), hashlib.sha256).hexdigest()
            request = Request(
                delivery["url"], data=delivery["payload"].encode(), method="POST",
                headers={
                    "Content-Type": "application/json", "X-Library-Event": delivery["event_type"],
                    "X-Library-Delivery": str(delivery["delivery_id"]), "X-Library-Signature": f"sha256={signature}",
                },
            )
            try:
                with urlopen(request, timeout=15) as response:
                    response_status = int(getattr(response, "status", None) or response.getcode())
                    if not 200 <= response_status < 300:
                        raise OSError(f"Webhook returned HTTP {response_status}.")
            except (HTTPError, URLError, OSError, ValueError) as exc:
                status = "failed" if attempt >= 5 else "queued"
                with conn:
                    conn.execute(
                        "UPDATE webhook_deliveries SET status = ?, response_status = NULL, error = ?, next_attempt_at = datetime('now', ?) WHERE delivery_id = ?",
                        (status, str(exc)[:500], f"+{min(2 ** attempt, 60)} seconds", delivery["delivery_id"]),
                    )
                failed += 1
            else:
                with conn:
                    conn.execute(
                        "UPDATE webhook_deliveries SET status = 'sent', response_status = ?, sent_at = CURRENT_TIMESTAMP, error = '' WHERE delivery_id = ?",
                        (response_status, delivery["delivery_id"]),
                    )
                sent += 1
    return sent, failed


def main():
    parser = argparse.ArgumentParser(description="Deliver queued library webhook events.")
    parser.add_argument("--limit", type=int, default=20)
    args = parser.parse_args()
    sent, failed = run_webhook_deliveries(limit=args.limit)
    print(f"Delivered {sent} webhook(s); {failed} attempt(s) failed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
