import re
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from backend.library_app.app import app
from backend.library_app.database import connect_db, create_tables


class CatalogDuplicateTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.database = Path(folder.name) / "library.db"
        app.config.update(TESTING=True, DATABASE=self.database, SECRET_KEY="catalog-duplicate-test")
        create_tables(self.database)
        result = app.test_cli_runner().invoke(
            args=["create-staff", "--name", "Catalog Admin", "--email", "admin@example.test"],
            input="long-demo-password\nlong-demo-password\n",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.client = app.test_client()
        login_page = self.client.get("/")
        token = re.search(r'name="csrf-token" content="([^"]+)', login_page.text)[1]
        response = self.client.post(
            "/loginuser", json={"email": "admin@example.test", "password": "long-demo-password"},
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.token = re.search(r'name="csrf-token" content="([^"]+)', self.client.get("/index").text)[1]

    def test_detects_and_merges_duplicate_records(self):
        with closing(connect_db(self.database)) as conn, conn:
            target_id = conn.execute(
                """INSERT INTO books (title, author, available_copies, isbn, subject)
                   VALUES (?, ?, ?, ?, ?)""",
                ("Dune", "Frank Herbert", 1, "978-0132350884", ""),
            ).lastrowid
            source_id = conn.execute(
                """INSERT INTO books (title, author, available_copies, isbn, subject)
                   VALUES (?, ?, ?, ?, ?)""",
                ("Dune", "Frank Herbert", 0, "9780132350884", "Science fiction"),
            ).lastrowid
            conn.execute(
                "INSERT INTO book_copies (book_id, accession, shelf, branch_id, status) VALUES (?, ?, ?, ?, ?)",
                (target_id, "DUNE-TARGET", "A1", 1, "available"),
            )
            conn.execute(
                "INSERT INTO book_copies (book_id, accession, shelf, branch_id, status) VALUES (?, ?, ?, ?, ?)",
                (source_id, "DUNE-SOURCE", "A2", 1, "loaned"),
            )
            member_id = conn.execute(
                "INSERT INTO members (name, email) VALUES (?, ?)", ("Reader", "reader@example.test")
            ).lastrowid
            conn.execute(
                "INSERT INTO borrowing (member_id, book_id, borrow_date) VALUES (?, ?, CURRENT_DATE)",
                (member_id, source_id),
            )
            conn.execute(
                """INSERT INTO reservations (book_id, member_id, branch_id, status)
                   VALUES (?, ?, ?, 'waiting')""", (source_id, member_id, 1)
            )

        page = self.client.get("/catalog/duplicates")
        self.assertEqual(page.status_code, 200, page.text)
        self.assertIn("Catalog duplicates", page.text)
        self.assertIn("Dune", page.text)
        self.assertIn("9780132350884", page.text)

        response = self.client.post(
            f"/catalog/duplicates/{source_id}/merge/{target_id}",
            data={"reason": "Remove duplicate imported title"},
            headers={"X-CSRF-Token": self.token},
        )
        self.assertEqual(response.status_code, 302, response.text)

        with closing(connect_db(self.database)) as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM books WHERE book_id = ?", (source_id,)).fetchone())
            target = conn.execute("SELECT subject, available_copies FROM books WHERE book_id = ?", (target_id,)).fetchone()
            self.assertEqual(target["subject"], "Science fiction")
            self.assertEqual(target["available_copies"], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM book_copies WHERE book_id = ?", (target_id,)).fetchone()[0], 2)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM borrowing WHERE book_id = ?", (target_id,)).fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM reservations WHERE book_id = ?", (target_id,)).fetchone()[0], 1)
            history = conn.execute(
                "SELECT source_book_id, target_book_id, copies_moved, reason FROM catalog_merge_history"
            ).fetchone()
            self.assertEqual((history["source_book_id"], history["target_book_id"]), (source_id, target_id))
            self.assertEqual(history["copies_moved"], 1)
            self.assertEqual(history["reason"], "Remove duplicate imported title")


if __name__ == "__main__":
    unittest.main()
