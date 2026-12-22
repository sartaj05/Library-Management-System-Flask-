"""Safe staff-facing backup and staged restore management."""

import os
from datetime import datetime, timezone
from pathlib import Path

from flask import Blueprint, current_app, render_template, request

from ..services.maintenance import restore_encrypted_snapshot, write_encrypted_snapshot, write_snapshot
from .staff import admin_required

backup = Blueprint("backup", __name__)


def backup_directory():
    configured = current_app.config.get("BACKUP_DIRECTORY") or os.environ.get("LIBRARY_BACKUP_DIRECTORY")
    return Path(configured) if configured else Path(current_app.config["DATABASE"]).resolve().parent / "backups"


def list_backups(directory):
    if not directory.exists():
        return []
    records = []
    for path in directory.glob("library-*"):
        if not path.is_file() or path.suffix not in (".sqlite3", ".enc"):
            continue
        stat = path.stat()
        records.append({"name": path.name, "size": stat.st_size, "modified": datetime.fromtimestamp(stat.st_mtime, timezone.utc)})
    return sorted(records, key=lambda item: item["modified"], reverse=True)


def _render(message=None, error=None):
    directory = backup_directory()
    return render_template("backups.html", backups=list_backups(directory), backup_directory=str(directory), message=message, error=error)


@backup.route("/staff/backups", methods=("GET", "POST"))
@admin_required
def management():
    if request.method == "POST":
        if request.form.get("action") != "backup":
            return _render(error="Choose a valid backup action."), 400
        directory = backup_directory()
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        key = os.environ.get("LIBRARY_BACKUP_KEY", "")
        destination = directory / f"library-{stamp}.sqlite3{'.enc' if key else ''}"
        try:
            saved = write_encrypted_snapshot(current_app.config["DATABASE"], destination, key) if key else write_snapshot(current_app.config["DATABASE"], destination)
        except (OSError, ValueError) as exc:
            return _render(error=f"Backup could not be created: {exc}"), 500
        return _render(message=f"Backup created: {saved.name}")
    return _render()


@backup.post("/staff/backups/restore")
@admin_required
def stage_restore():
    if request.form.get("confirmation", "") != "RESTORE":
        return _render(error="Type RESTORE to confirm a staged restore."), 400
    filename = request.form.get("filename", "")
    directory = backup_directory()
    source = (directory / Path(filename).name).resolve()
    if Path(filename).name != filename or source.parent != directory.resolve() or not source.is_file():
        return _render(error="Choose an existing backup file."), 404
    restored_directory = directory / "restored"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    destination = restored_directory / f"{source.stem}-restored-{stamp}.sqlite3"
    try:
        if source.name.endswith(".enc"):
            restored = restore_encrypted_snapshot(source, destination, os.environ.get("LIBRARY_BACKUP_KEY", ""))
        else:
            restored = write_snapshot(source, destination)
    except (OSError, ValueError) as exc:
        return _render(error=f"Restore staging failed: {exc}"), 422
    return _render(message=f"Staged restore created: {restored.name}. The live database was not replaced.")
