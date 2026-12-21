"""Worker for email reminders and ready-hold notifications."""

import argparse
import time
from contextlib import closing
from datetime import date

from ..database import connect_db
from ..routes.reminders import candidates, deliver_reminders
from ..routes.reservations import deliver_ready_holds
from ..services.mailer import check_mail_settings


def main():
    parser = argparse.ArgumentParser(description="Preview or send configured library reminders.")
    parser.add_argument("--send", action="store_true")
    parser.add_argument("--interval-minutes", type=int, choices=range(1, 1441), metavar="1?1440")
    args = parser.parse_args()
    if not args.send:
        with closing(connect_db()) as conn:
            print(f"{sum(1 for _ in candidates(conn, date.today()))} eligible reminder(s). No email sent.")
        return
    try:
        check_mail_settings()
    except ValueError as exc:
        parser.error(str(exc))
    while True:
        sent, failed = deliver_reminders()
        holds_sent, holds_failed = deliver_ready_holds()
        print(f"Reminders: {sent} sent, {failed} failed. Holds: {holds_sent} sent, {holds_failed} failed.", flush=True)
        if not args.interval_minutes:
            return
        time.sleep(args.interval_minutes * 60)


if __name__ == "__main__":
    main()
