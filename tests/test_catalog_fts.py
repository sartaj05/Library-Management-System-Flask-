import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from backend.library_app.database import connect_db, create_tables


class CatalogFtsTest(unittest.TestCase):
    def test_catalog_fts_indexes_and_updates_titles(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "library.db"
            create_tables(database)
            with closing(connect_db(database)) as conn, conn:
                conn.execute("INSERT INTO books (title, author, available_copies) VALUES (?, ?, ?)", ("Dune", "Frank Herbert", 1))
                result = conn.execute(
                    "SELECT book_id FROM catalog_fts WHERE catalog_fts MATCH ?", ('"Dune"*',)
                ).fetchall()
                self.assertEqual(len(result), 1)
                conn.execute("UPDATE books SET title = ? WHERE book_id = ?", ("Dune Messiah", result[0][0]))
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM catalog_fts WHERE catalog_fts MATCH ?", ('"Messiah"*',)).fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()

