"""Command-line worker for database backup and restore operations."""

import argparse
import os
import sqlite3
from pathlib import Path

from ..services.maintenance import (
    database_path, restore_encrypted_snapshot, run_backups, write_snapshot,
)


def main():
    parser = argparse.ArgumentParser(description="Back up or restore a library database.")
    commands = parser.add_subparsers(dest="command", required=True)
    backup = commands.add_parser("backup")
    backup.add_argument("--directory", type=Path, default=Path("backups"))
    backup.add_argument("--interval-hours", type=int, choices=range(1, 169), metavar="1?168")
    backup.add_argument("--mirror-directory", type=Path)
    backup.add_argument("--retention-days", type=int, default=30)
    restore = commands.add_parser("restore")
    restore.add_argument("source", type=Path)
    restore.add_argument("--destination", type=Path)
    args = parser.parse_args()
    if args.command == "backup":
        return run_backups(
            args.directory, (args.interval_hours or 0) * 3600,
            os.environ.get("LIBRARY_BACKUP_KEY"), args.mirror_directory, args.retention_days,
        )
    try:
        destination = args.destination or database_path()
        if args.source.name.endswith(".enc"):
            restored = restore_encrypted_snapshot(args.source, destination, os.environ.get("LIBRARY_BACKUP_KEY"))
        else:
            restored = write_snapshot(args.source, destination)
    except (OSError, sqlite3.Error, ValueError) as exc:
        parser.exit(1, f"Restore failed: {exc}\n")
    print(f"Restored {restored}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
