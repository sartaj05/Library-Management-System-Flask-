"""Worker for expiring holds and assigning available copies."""

import argparse
import time
from contextlib import closing

from ..database import connect_db
from ..routes.reservations import refresh_waitlists


def main():
    parser = argparse.ArgumentParser(description="Expire holds and assign the next available copies.")
    parser.add_argument("--interval-minutes", type=int, choices=range(1, 1441), metavar="1?1440")
    args = parser.parse_args()
    while True:
        with closing(connect_db()) as conn, conn:
            refresh_waitlists(conn)
        if not args.interval_minutes:
            break
        time.sleep(args.interval_minutes * 60)


if __name__ == "__main__":
    main()
