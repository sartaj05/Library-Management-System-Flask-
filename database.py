import os
import sqlite3
from contextlib import closing
from pathlib import Path

DEFAULT_DATABASE = Path(__file__).with_name("library.db")


def connect_db(path=None):
    conn = sqlite3.connect(path or os.environ.get("LIBRARY_DATABASE") or DEFAULT_DATABASE)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def add_staff_roles(conn):
    conn.execute("ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'librarian' CHECK (role IN ('admin', 'librarian'))")
    conn.execute("ALTER TABLE users ADD COLUMN active INTEGER NOT NULL DEFAULT 0")
    conn.execute("ALTER TABLE users ADD COLUMN session_version INTEGER NOT NULL DEFAULT 0")


MIGRATIONS = (add_staff_roles,)


def create_tables(path=None):
    with closing(connect_db(path)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.cursor()
        # Create books table
        cursor.execute('''
        CREATE TABLE IF NOT EXISTS books (
            book_id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            author TEXT NOT NULL,
            available_copies INTEGER NOT NULL
        )
        ''')

        # Create members table
        cursor.execute('''
        CREATE TABLE IF NOT EXISTS members (
            member_id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            email TEXT NOT NULL
        )
        ''')

        # Create borrowing table
        cursor.execute('''
        CREATE TABLE IF NOT EXISTS borrowing (
            borrow_id INTEGER PRIMARY KEY,
            member_id INTEGER,
            book_id INTEGER,
            borrow_date TEXT,
            return_date TEXT,
            FOREIGN KEY(member_id) REFERENCES members(member_id),
            FOREIGN KEY(book_id) REFERENCES books(book_id)
        )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                email TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        cursor.execute('''
        CREATE TABLE IF NOT EXISTS latefee (
            borrow_id INTEGER PRIMARY KEY,
            date TEXT NOT NULL,
            fees INTEGER
        )
        ''')

        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > len(MIGRATIONS):
            raise RuntimeError("This database requires a newer application version.")
        for number, migration in enumerate(MIGRATIONS[version:], start=version + 1):
            migration(conn)
            conn.execute(f"PRAGMA user_version = {number}")


if __name__ == "__main__":
    create_tables()
