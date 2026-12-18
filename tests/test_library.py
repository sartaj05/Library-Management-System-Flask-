import re
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from app import app
from database import add_staff_roles, connect_db, create_tables


class LibraryTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.database = Path(folder.name) / "library.db"
        app.config.update(TESTING=True, DATABASE=self.database, SECRET_KEY="test-key")
        create_tables(self.database)
        cli = app.test_cli_runner()
        result = cli.invoke(
            args=["create-staff", "--name", "Admin", "--email", "admin@example.test"],
            input="long-demo-password\nlong-demo-password\n",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.client = app.test_client()
        page = self.client.get("/")
        token = re.search(r'name="csrf-token" content="([^"]+)', page.text)[1]
        response = self.client.post(
            "/loginuser", json={"email": "admin@example.test", "password": "long-demo-password"},
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.token = re.search(r'name="csrf-token" content="([^"]+)', self.client.get("/index").text)[1]

    def post(self, path, **kwargs):
        return self.client.post(path, headers={"X-CSRF-Token": self.token}, **kwargs)

    def add_book_and_members(self):
        response = self.post("/addbook", data={"bookTitle": "Sample", "bookAuthor": "Author", "availableCopies": 2})
        self.assertEqual(response.status_code, 200, response.text)
        with closing(connect_db(self.database)) as conn, conn:
            conn.executemany("INSERT INTO members (name, email) VALUES (?, ?)", [
                ("One", "one@example.test"), ("Two", "two@example.test"),
            ])

    def test_independent_copies_and_return(self):
        self.add_book_and_members()
        first = self.post("/borrow", json={"member_id": 1, "accession": "BOOK-1-001"})
        second = self.post("/borrow", json={"member_id": 2, "accession": "BOOK-1-002"})
        self.assertEqual(first.status_code, 201, first.text)
        self.assertEqual(second.status_code, 201, second.text)
        self.assertEqual(self.post("/borrow", json={"member_id": 2, "accession": "BOOK-1-001"}).status_code, 409)
        self.assertEqual(self.client.get("/books").json[0]["availableCopies"], 0)
        result = self.post("/return", json={"borrow_id": first.json["borrow_id"]})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(self.client.get("/books").json[0]["availableCopies"], 1)
        self.assertIn("BOOK-1-002", self.client.get("/books/1/copies").text)

    def test_legacy_inventory_migration(self):
        legacy_path = self.database.with_name("legacy.db")
        with patch("database.MIGRATIONS", (add_staff_roles,)):
            create_tables(legacy_path)
        with closing(connect_db(legacy_path)) as conn, conn:
            conn.execute("INSERT INTO books VALUES (1, 'Legacy', 'Author', 2)")
            conn.execute("INSERT INTO members VALUES (1, 'Reader', 'reader@example.test')")
            conn.execute("INSERT INTO borrowing VALUES (1, 1, 1, '2025-01-01 09:00:00', NULL)")
        create_tables(legacy_path)
        create_tables(legacy_path)
        with closing(connect_db(legacy_path)) as conn:
            copies = conn.execute("SELECT status FROM book_copies ORDER BY copy_id").fetchall()
            self.assertEqual([row["status"] for row in copies], ["loaned", "available"])
            self.assertEqual(conn.execute("SELECT copy_id FROM borrowing").fetchone()[0], 1)

    def test_void_checkout_keeps_history_and_releases_copy(self):
        self.add_book_and_members()
        loan = self.post("/borrow", json={"member_id": 1, "accession": "BOOK-1-001"}).json["borrow_id"]
        self.assertEqual(self.post(f"/loans/{loan}/void", data={"reason": "Wrong member"}).status_code, 302)
        self.assertEqual(self.post(f"/loans/{loan}/void", data={"reason": "Repeated"}).status_code, 409)
        self.assertEqual(self.post("/return", json={"borrow_id": loan}).status_code, 404)
        self.assertIn("Wrong member", self.client.get(f"/loans/{loan}").text)
        self.assertEqual(self.post("/borrow", json={"member_id": 2, "accession": "BOOK-1-001"}).status_code, 201)
        self.assertEqual(self.post("/return", json={"accession": "BOOK-1-001"}).status_code, 200)
        self.assertEqual(self.post("/return", json={"accession": "BOOK-1-001"}).status_code, 404)

    def test_due_dates_renewals_limit_and_overdue_fines(self):
        self.add_book_and_members()
        response = self.post("/loan-policies", data={
            "member_type": "general", "loan_days": 7, "loan_limit": 1,
            "renewal_limit": 1, "daily_fee_cents": 150,
        })
        self.assertEqual(response.status_code, 302, response.text)
        first = self.post("/borrow", json={"member_id": 1, "book_id": 1})
        self.assertEqual(first.status_code, 201, first.text)
        loan_id = first.json["borrow_id"]
        self.assertEqual(self.post("/borrow", json={"member_id": 1, "book_id": 1}).status_code, 409)
        self.assertEqual(self.post(f"/loans/{loan_id}/renew").status_code, 302)
        self.assertEqual(self.post(f"/loans/{loan_id}/renew").status_code, 409)
        returned = self.post("/return", json={"borrow_id": loan_id})
        self.assertEqual(returned.json["late_fee"], 0)
        second = self.post("/borrow", json={"member_id": 1, "book_id": 1}).json["borrow_id"]
        with closing(connect_db(self.database)) as conn, conn:
            conn.execute("UPDATE borrowing SET due_date = date('now', 'localtime', '-2 days') WHERE borrow_id = ?", (second,))
        response = self.post("/return", json={"borrow_id": second})
        self.assertEqual(response.json["late_fee"], 3)
