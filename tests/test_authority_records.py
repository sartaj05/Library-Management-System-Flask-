import re
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from backend.library_app.app import app
from backend.library_app.database import connect_db, create_tables


class AuthorityRecordsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.database = Path(folder.name) / "library.db"
        app.config.update(TESTING=True, DATABASE=self.database, SECRET_KEY="authority-test")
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

    def test_authorities_link_new_books_and_rename_linked_titles(self):
        author = self.client.post(
            "/catalog/authorities",
            data={"kind": "author", "heading": "Andrew Hunt", "description": "Primary author heading"},
            headers={"X-CSRF-Token": self.token},
        )
        subject = self.client.post(
            "/catalog/authorities",
            data={"kind": "subject", "heading": "Software engineering", "description": ""},
            headers={"X-CSRF-Token": self.token},
        )
        self.assertEqual(author.status_code, 302, author.text)
        self.assertEqual(subject.status_code, 302, subject.text)

        with closing(connect_db(self.database)) as conn:
            records = conn.execute(
                "SELECT authority_id, kind, heading FROM authority_records ORDER BY kind"
            ).fetchall()
            author_id = next(row["authority_id"] for row in records if row["kind"] == "author")
            subject_id = next(row["authority_id"] for row in records if row["kind"] == "subject")

        page = self.client.get("/catalog/authorities")
        self.assertEqual(page.status_code, 200, page.text)
        self.assertIn("Andrew Hunt", page.text)
        self.assertIn("Software engineering", page.text)
        add_page = self.client.get("/addBook")
        self.assertIn('value="%s"' % author_id, add_page.text)
        self.assertIn('value="%s"' % subject_id, add_page.text)

        response = self.client.post(
            "/addbook",
            data={
                "bookTitle": "The Pragmatic Programmer",
                "bookAuthor": "Ignored free text",
                "availableCopies": "1",
                "isbn": "9780132350884",
                "subject": "Ignored subject",
                "author_authority_id": str(author_id),
                "subject_authority_id": str(subject_id),
                "branch_id": "1",
            },
            headers={"X-CSRF-Token": self.token},
        )
        self.assertEqual(response.status_code, 200, response.text)

        with closing(connect_db(self.database)) as conn:
            book = conn.execute(
                "SELECT author, subject, author_authority_id, subject_authority_id FROM books"
            ).fetchone()
            self.assertEqual(book["author"], "Andrew Hunt")
            self.assertEqual(book["subject"], "Software engineering")
            self.assertEqual(book["author_authority_id"], author_id)
            self.assertEqual(book["subject_authority_id"], subject_id)

        response = self.client.post(
            f"/catalog/authorities/{author_id}",
            data={"heading": "Hunt, Andrew", "description": "Inverted authorized heading"},
            headers={"X-CSRF-Token": self.token},
        )
        self.assertEqual(response.status_code, 302, response.text)
        with closing(connect_db(self.database)) as conn:
            self.assertEqual(conn.execute("SELECT heading FROM authority_records WHERE authority_id = ?", (author_id,)).fetchone()[0], "Hunt, Andrew")
            self.assertEqual(conn.execute("SELECT author FROM books").fetchone()[0], "Hunt, Andrew")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM catalog_fts WHERE catalog_fts MATCH ?", ('"Hunt"*',)).fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
