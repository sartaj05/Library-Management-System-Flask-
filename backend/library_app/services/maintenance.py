import os
import shutil
import sqlite3
import sys
import tempfile
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..database import DEFAULT_DATABASE, MIGRATIONS
from cryptography.fernet import Fernet, InvalidToken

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


def write_encrypted_snapshot(source, destination, key):
    """Verify a SQLite snapshot, then encrypt it using a Fernet key."""
    if not key:
        raise ValueError("LIBRARY_BACKUP_KEY is required for encrypted backups.")
    try:
        cipher = Fernet(key.encode() if isinstance(key, str) else key)
    except (TypeError, ValueError) as exc:
        raise ValueError("LIBRARY_BACKUP_KEY must be a valid Fernet key.") from exc
    destination = Path(destination).absolute()
    if destination.exists():
        raise FileExistsError(f"Destination is already in use: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
        plain = Path(directory) / "verified.sqlite3"
        write_snapshot(source, plain)
        encrypted = cipher.encrypt(plain.read_bytes())
        partial = Path(directory) / "encrypted.partial"
        partial.write_bytes(encrypted)
        os.link(partial, destination)
    return destination


def restore_encrypted_snapshot(source, destination, key):
    """Decrypt an encrypted snapshot into a verified, non-overwriting SQLite file."""
    if not key:
        raise ValueError("LIBRARY_BACKUP_KEY is required to restore encrypted backups.")
    try:
        cipher = Fernet(key.encode() if isinstance(key, str) else key)
        plain = cipher.decrypt(Path(source).read_bytes())
    except (InvalidToken, OSError, TypeError, ValueError) as exc:
        raise ValueError("The encrypted backup could not be authenticated or read.") from exc
    with tempfile.TemporaryDirectory() as directory:
        temporary = Path(directory) / "decrypted.sqlite3"
        temporary.write_bytes(plain)
        return write_snapshot(temporary, destination)


def prune_backups(directory, retention_days=30):
    if retention_days < 1:
        raise ValueError("Backup retention must be at least one day.")
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    removed = 0
    for path in Path(directory).glob("library-*.sqlite3*"):
        modified = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        if modified < cutoff:
            path.unlink()
            removed += 1
    return removed


def backup_now(directory, encryption_key=None, mirror_directory=None, retention_days=30):
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    directory = Path(directory)
    destination = directory / (f"library-{stamp}.sqlite3.enc" if encryption_key else f"library-{stamp}.sqlite3")
    saved = (write_encrypted_snapshot(database_path(), destination, encryption_key)
             if encryption_key else write_snapshot(database_path(), destination))
    if mirror_directory:
        mirror = Path(mirror_directory)
        mirror.mkdir(parents=True, exist_ok=True)
        mirrored = mirror / saved.name
        if mirrored.exists():
            raise FileExistsError(f"Mirror destination is already in use: {mirrored}")
        shutil.copy2(saved, mirrored)
        prune_backups(mirror, retention_days)
    prune_backups(directory, retention_days)
    return saved


def run_backups(directory, interval, encryption_key=None, mirror_directory=None, retention_days=30):
    if not encryption_key:
        print("Backup failed: set LIBRARY_BACKUP_KEY to enable encrypted backups.", file=sys.stderr, flush=True)
        return 1
    while True:
        try:
            print(f"Saved {backup_now(directory, encryption_key, mirror_directory, retention_days)}", flush=True)
        except (OSError, sqlite3.Error, ValueError) as exc:
            print(f"Backup failed: {exc}", file=sys.stderr, flush=True)
            if not interval:
                return 1
            time.sleep(min(interval, 300))
        else:
            if not interval:
                return 0
            time.sleep(interval)
