"""Pre-migration snapshots and safe schema recovery helpers."""

import os
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


def create_pre_migration_backup(database, from_version):
    source = Path(database).resolve()
    if not source.exists():
        return None
    backup_dir = source.parent / "backups" / "migrations"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    destination = backup_dir / f"{source.stem}.pre-migration-v{from_version}-{stamp}.sqlite3"
    with tempfile.NamedTemporaryFile(dir=backup_dir, suffix=".partial", delete=False) as file:
        partial = Path(file.name)
    try:
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original:
            with closing(sqlite3.connect(partial)) as snapshot:
                original.backup(snapshot, pages=128)
                if snapshot.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise ValueError("Pre-migration backup failed SQLite integrity verification.")
        os.link(partial, destination)
    finally:
        partial.unlink(missing_ok=True)
    return destination


def restore_migration_backup(source, destination):
    from .maintenance import write_snapshot

    return write_snapshot(source, destination)

