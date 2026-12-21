import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from werkzeug.security import generate_password_hash

from backend.library_app.app import create_app
from backend.library_app.database import connect_db, create_tables
from backend.library_app.services.book_metadata import MetadataLookupError, lookup_isbn


class BookMetadataTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.database = Path(self.directory.name) / "library.db"
        create_tables(self.database)
        self.app = create_app({
            "TESTING": True,
            "DATABASE": self.database,
            "SECRET_KEY": "metadata-test-secret",
        })
        self.client = self.app.test_client()
        with closing(connect_db(self.database)) as conn, conn:
            conn.execute(
                "INSERT INTO users (username, email, password_hash, role, active) VALUES (?, ?, ?, ?, 1)",
                ("admin", "admin@example.test", generate_password_hash("password"), "admin"),
            )
            conn.execute(
                "INSERT INTO books (title, author, available_copies, isbn, subject) VALUES (?, ?, ?, ?, ?)",
                ("Old title", "Old author", 0, "9780000000001", "Old subject"),
            )
        with self.client.session_transaction() as session:
            session["staff_id"] = 1
            session["staff_version"] = 0
            session["csrf_token"] = "metadata-csrf"

    def tearDown(self):
        self.directory.cleanup()

    def test_lookup_normalizes_provider_record(self):
        response = Mock()
        response.json.return_value = {
            "ISBN:9780140328721": {
                "title": "Fantastic Mr Fox",
                "authors": [{"name": "Roald Dahl"}],
                "subjects": [{"name": "Foxes"}],
                "cover": {"medium": "http://covers.example.test/medium.jpg"},
                "url": "http://openlibrary.org/works/OL1W",
            }
        }
        with patch("backend.library_app.services.book_metadata.requests.get", return_value=response):
            result = lookup_isbn("978-0140328721")
        response.raise_for_status.assert_called_once_with()
        self.assertEqual(result["isbn"], "9780140328721")
        self.assertEqual(result["author"], "Roald Dahl")
        self.assertTrue(result["cover_url"].startswith("https://"))

    def test_unknown_isbn_is_reported(self):
        response = Mock()
        response.json.return_value = {}
        with patch("backend.library_app.services.book_metadata.requests.get", return_value=response):
            with self.assertRaises(MetadataLookupError):
                lookup_isbn("9780140328721")

    def test_staff_can_store_lookup_metadata(self):
        response = Mock()
        response.json.return_value = {
            "ISBN:9780140328721": {
                "title": "Fantastic Mr Fox",
                "authors": [{"name": "Roald Dahl"}],
                "subjects": [{"name": "Foxes"}],
                "cover": {"large": "https://covers.example.test/large.jpg"},
            }
        }
        with patch("backend.library_app.services.book_metadata.requests.get", return_value=response):
            result = self.client.post(
                "/books/1/metadata/lookup",
                data={"isbn": "978-0140328721", "overwrite": "1"},
                headers={"X-CSRF-Token": "metadata-csrf", "Accept": "application/json"},
            )
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json["metadata"]["title"], "Fantastic Mr Fox")
        with closing(connect_db(self.database)) as conn:
            book = conn.execute("SELECT title, author, cover_url, metadata_source, metadata_checked_at FROM books WHERE book_id = 1").fetchone()
        self.assertEqual(book["title"], "Fantastic Mr Fox")
        self.assertEqual(book["author"], "Roald Dahl")
        self.assertTrue(book["cover_url"])
        self.assertTrue(book["metadata_source"])
        self.assertTrue(book["metadata_checked_at"])


if __name__ == "__main__":
    unittest.main()
