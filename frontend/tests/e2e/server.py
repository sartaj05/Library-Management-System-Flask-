"""Seed a disposable database and serve the Flask app for browser tests."""

import os
import sys
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

database = Path(os.environ.get("LIBRARY_E2E_DATABASE", ROOT / "instance" / "playwright-e2e.db"))
database.parent.mkdir(parents=True, exist_ok=True)
if database.exists():
    database.unlink()

os.environ["LIBRARY_DATABASE"] = str(database)
os.environ.setdefault("LIBRARY_ENV", "test")

from backend.library_app.app import app  # noqa: E402
from backend.library_app.database import connect_db, create_tables  # noqa: E402
from backend.library_app.routes.staff import save_staff  # noqa: E402


def seed_database():
    create_tables(database)
    with closing(connect_db(database)) as conn, conn:
        save_staff(conn, "E2E Administrator", "admin@example.test", "admin", "long-demo-password")
        book_id = conn.execute(
            "INSERT INTO books (title, author, available_copies) VALUES (?, ?, ?)",
            ("The Pragmatic Programmer", "Andrew Hunt", 1),
        ).lastrowid
        conn.execute(
            "INSERT INTO book_copies (book_id, accession, shelf, branch_id) VALUES (?, ?, ?, ?)",
            (book_id, "E2E-BOOK-001", "E2E-A1", 1),
        )


if __name__ == "__main__":
    seed_database()
    pid_file = ROOT / "instance" / "playwright-e2e.pid"
    pid_file.write_text(str(os.getpid()), encoding="utf-8")
    try:
        app.run(host="127.0.0.1", port=8000, debug=False, use_reloader=False)
    finally:
        pid_file.unlink(missing_ok=True)
