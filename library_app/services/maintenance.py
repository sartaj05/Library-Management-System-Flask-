import argparse
import os
import sqlite3
import sys
import tempfile
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from ..database import DEFAULT_DATABASE, MIGRATIONS

REQUIRED_TABLES = {"books", "members", "borrowing", "users", "latefee"}


def database_path():
    return Path(os.environ.get("LIBRARY_DATABASE") or DEFAULT_DATABASE)


def write_snapshot(source, destination):
    """Write a verified SQLite snapshot without replacing an existing destination."""
    source, destination = Path(source).resolve(), Path(destination).absolute()
    if destination.exists() or any(Path(str(destination) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
        raise FileExistsError(f"Destination is already in use: {destination}")

    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=destination.parent, suffix=".partial", delete=False) as file:
        partial = Path(file.name)
    try:
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original:
            with closing(sqlite3.connect(partial)) as snapshot:
                original.backup(snapshot, pages=128)
                if snapshot.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise ValueError("SQLite integrity check failed.")
                tables = {name for name, in snapshot.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
                if not REQUIRED_TABLES <= tables:
                    raise ValueError("The source is missing library tables.")
                if snapshot.execute("PRAGMA user_version").fetchone()[0] > len(MIGRATIONS):
                    raise ValueError("The source requires a newer application version.")
        os.link(partial, destination)
    finally:
        partial.unlink(missing_ok=True)
    return destination


def backup_now(directory):
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    return write_snapshot(database_path(), Path(directory) / f"library-{stamp}.sqlite3")


def run_backups(directory, interval):
    while True:
        try:
            print(f"Saved {backup_now(directory)}", flush=True)
        except (OSError, sqlite3.Error, ValueError) as exc:
            print(f"Backup failed: {exc}", file=sys.stderr, flush=True)
            if not interval:
                return 1
            time.sleep(min(interval, 300))
        else:
            if not interval:
                return 0
            time.sleep(interval)


def main():
    parser = argparse.ArgumentParser(description="Back up or restore a library database.")
    commands = parser.add_subparsers(dest="command", required=True)
    backup = commands.add_parser("backup")
    backup.add_argument("--directory", type=Path, default=Path("backups"))
    backup.add_argument("--interval-hours", type=int, choices=range(1, 169), metavar="1?168")
    restore = commands.add_parser("restore")
    restore.add_argument("source", type=Path)
    restore.add_argument("--destination", type=Path)
    args = parser.parse_args()
    if args.command == "backup":
        return run_backups(args.directory, (args.interval_hours or 0) * 3600)
    try:
        restored = write_snapshot(args.source, args.destination or database_path())
    except (OSError, sqlite3.Error, ValueError) as exc:
        parser.exit(1, f"Restore failed: {exc}\n")
    print(f"Restored {restored}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
