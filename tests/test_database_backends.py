import os
import unittest
from unittest.mock import patch

from backend.library_app.config import default_config
from backend.library_app.database_backends import _translate_sql, is_postgresql_database


class DatabaseBackendTest(unittest.TestCase):
    def test_detects_postgresql_urls(self):
        self.assertTrue(is_postgresql_database("postgresql://library:secret@db/library"))
        self.assertTrue(is_postgresql_database("postgres://library:secret@db/library"))
        self.assertFalse(is_postgresql_database("instance/library.db"))

    def test_translates_common_sqlite_placeholders(self):
        translated = _translate_sql("INSERT OR IGNORE INTO users (email) VALUES (?)")
        self.assertIn("ON CONFLICT DO NOTHING", translated)
        self.assertIn("%s", translated)
        self.assertEqual(_translate_sql("BEGIN IMMEDIATE"), "BEGIN")

    def test_configuration_accepts_postgresql_database_url(self):
        with patch.dict(os.environ, {"LIBRARY_DATABASE": "postgresql://localhost/library"}):
            self.assertEqual(default_config("production")["DATABASE"], "postgresql://localhost/library")


if __name__ == "__main__":
    unittest.main()

