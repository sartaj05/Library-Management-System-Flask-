import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from backend.library_app.services.migrations import create_pre_migration_backup


class MigrationSafetyTest(unittest.TestCase):
    def test_pre_migration_backup_is_integrity_checked(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "library.db"
            with closing(sqlite3.connect(source)) as conn:
                conn.execute("CREATE TABLE members (member_id INTEGER PRIMARY KEY, name TEXT)")
                conn.execute("INSERT INTO members VALUES (1, 'Reader')")
                conn.commit()
            backup = create_pre_migration_backup(source, 4)
            self.assertTrue(backup.exists())
            with closing(sqlite3.connect(backup)) as conn:
                self.assertEqual(conn.execute("PRAGMA quick_check").fetchone()[0], "ok")
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM members").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()

