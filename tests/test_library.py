import json
import re
import time
from importlib.util import find_spec
import tempfile
import unittest
from contextlib import closing
from datetime import date, timedelta
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from openpyxl import Workbook, load_workbook

from backend.library_app.app import app
from backend.library_app.database import add_staff_roles, connect_db, create_tables
from backend.library_app.services.maintenance import write_snapshot
from backend.library_app.services.sessions import session_hash
from backend.library_app.routes.reminders import deliver_reminders
from backend.library_app.routes.reservations import deliver_ready_holds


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
        with patch("backend.library_app.database.MIGRATIONS", (add_staff_roles,)):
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

    def test_fine_policy_applies_grace_cap_and_lost_penalty(self):
        self.add_book_and_members()
        response = self.post("/loan-policies", data={
            "member_type": "general", "loan_days": 7, "loan_limit": 5,
            "renewal_limit": 1, "daily_fee_cents": 100, "grace_days": 1,
            "max_fee_cents": 150, "lost_fee_cents": 500, "damaged_fee_cents": 250,
        })
        self.assertEqual(response.status_code, 302, response.text)
        first = self.post("/borrow", json={"member_id": 1, "accession": "BOOK-1-001"}).json["borrow_id"]
        with closing(connect_db(self.database)) as conn, conn:
            conn.execute("UPDATE borrowing SET due_date = date('now', 'localtime', '-3 days') WHERE borrow_id = ?", (first,))
        returned = self.post("/return", json={"borrow_id": first})
        self.assertEqual(returned.json["late_fee"], 1.5)
        lost = self.post("/borrow", json={"member_id": 2, "accession": "BOOK-1-002"}).json["borrow_id"]
        self.assertEqual(self.post("/copies/2/lost", data={"reason": "Replacement charge"}).status_code, 302)
        with closing(connect_db(self.database)) as conn:
            self.assertEqual(conn.execute("SELECT charge_cents FROM latefee WHERE borrow_id = ?", (lost,)).fetchone()[0], 500)

    def test_member_can_settle_fine_with_verified_online_checkout(self):
        self.add_book_and_members()
        self.post("/loan-policies", data={
            "member_type": "general", "loan_days": 7, "loan_limit": 5,
            "renewal_limit": 1, "daily_fee_cents": 100,
        })
        loan_id = self.post("/borrow", json={"member_id": 1, "accession": "BOOK-1-001"}).json["borrow_id"]
        with closing(connect_db(self.database)) as conn, conn:
            conn.execute("UPDATE borrowing SET due_date = date('now', 'localtime', '-1 day') WHERE borrow_id = ?", (loan_id,))
        self.assertEqual(self.post("/return", json={"borrow_id": loan_id}).json["late_fee"], 1)
        reader, csrf = self.member_client(1)
        from unittest.mock import Mock
        provider = Mock()
        provider.currency = "inr"
        provider.create_checkout_session.return_value = {"id": "cs_test", "url": "https://checkout.example.test/cs_test"}
        provider.retrieve_checkout_session.return_value = {
            "id": "cs_test", "status": "complete", "payment_status": "paid",
            "amount_total": 100, "payment_intent": "pi_test",
        }
        with patch("backend.library_app.routes.portal.StripeCheckoutProvider", return_value=provider):
            checkout = reader.post(f"/member/payments/{loan_id}/checkout", data={"csrf_token": csrf})
            self.assertEqual(checkout.status_code, 302)
            self.assertIn("checkout.example.test", checkout.location)
            self.assertIn("Pending", reader.get("/member").text)
            settled = reader.get("/member/payments/checkout/return/cs_test")
        self.assertEqual(settled.status_code, 302)
        with closing(connect_db(self.database)) as conn:
            fine = conn.execute("SELECT balance_cents FROM fine_balances WHERE borrow_id = ?", (loan_id,)).fetchone()
            session = conn.execute("SELECT status, provider_payment_id FROM online_payment_sessions WHERE provider_session_id = 'cs_test'").fetchone()
        self.assertEqual(fine["balance_cents"], 0)
        self.assertEqual((session["status"], session["provider_payment_id"]), ("paid", "pi_test"))
        self.assertIn("Paid", reader.get("/member").text)

    def test_custom_report_schedule_renders_due_file(self):
        self.assertEqual(self.client.get("/report-schedules").status_code, 200)
        response = self.post("/report-schedules", data={
            "name": "Daily overdue", "kind": "overdue", "format": "csv", "frequency": "daily",
            "start": "", "end": "", "class_name": "", "department": "", "branch_id": "",
        })
        self.assertEqual(response.status_code, 302, response.text)
        with closing(connect_db(self.database)) as conn, conn:
            conn.execute("UPDATE report_schedules SET next_run_at = '2000-01-01 00:00:00'")
        from backend.library_app.workers.reports import run_due_schedules
        output = self.database.parent / "scheduled-reports"
        files = run_due_schedules(self.database, output)
        self.assertEqual(len(files), 1)
        self.assertIn("Daily-overdue-1-", files[0].name)
        self.assertIn("Loan ID", files[0].read_text(encoding="utf-8-sig"))
        with closing(connect_db(self.database)) as conn:
            self.assertIsNotNone(conn.execute("SELECT last_run_at FROM report_schedules WHERE schedule_id = 1").fetchone()[0])

    def test_csv_preview_and_atomic_confirm(self):
        file = (BytesIO(b"title,author\nNew Title,Author\n"), "books.csv")
        response = self.post("/imports", data={"kind": "books", "sheet": file})
        self.assertIn("Preview of 1 books", response.text)
        token = re.search(r'name="token" value="([^"]+)', response.text)[1]
        self.assertEqual(self.client.get("/books").json, [])
        self.assertEqual(self.post("/imports/commit", data={"token": token}).status_code, 302)
        self.assertEqual(self.post("/imports/commit", data={"token": token}).status_code, 409)
        duplicate = self.post("/imports", data={
            "kind": "books", "sheet": (BytesIO(b"title,author\nOther,Author\nNew Title,Author\n"), "books.csv")
        })
        self.assertIn("Row 3", duplicate.text)
        self.assertIn("Blocked", duplicate.text)
        self.assertIn("1 ready", duplicate.text)
        self.assertNotIn('name="token"', duplicate.text)
        self.assertEqual(len(self.client.get("/books").json), 1)

    def test_excel_copy_preview_then_database_change(self):
        self.add_book_and_members()
        book = Workbook()
        book.active.append(["title", "author", "accession", "shelf"])
        book.active.append(["Sample", "Author", "XLSX-1", "First floor"])
        book.active.append(["Sample", "Author", "XLSX-2", "Second floor"])
        content = BytesIO()
        book.save(content)
        content.seek(0)
        page = self.post("/imports", data={"kind": "copies", "sheet": (content, "copies.xlsx")})
        token = re.search(r'name="token" value="([^"]+)', page.text)[1]
        self.assertEqual(self.post("/books/1/copies", data={"accession": "XLSX-2"}).status_code, 302)
        self.assertEqual(self.post("/imports/commit", data={"token": token}).status_code, 409)
        self.assertNotIn("XLSX-1", self.client.get("/books/1/copies").text)

    def test_catalog_import_dry_run_does_not_create_records_or_batch(self):
        response = self.post(
            "/imports",
            data={
                "kind": "books",
                "mode": "dry-run",
                "sheet": (BytesIO(b"title,author\nDry Run Title,Author\n"), "books.csv"),
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("Dry run complete", response.text)
        self.assertNotIn("Import all", response.text)
        with closing(connect_db(self.database)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM books WHERE title = 'Dry Run Title'").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM import_batches").fetchone()[0], 0)

    def test_bulk_inventory_update_changes_shelf_after_preview(self):
        self.add_book_and_members()
        page = self.post(
            "/imports",
            data={
                "kind": "inventory",
                "sheet": (BytesIO(b"accession,shelf,status,reason\nBOOK-1-001,B-12,available,Relabel\n"), "inventory.csv"),
            },
        )
        self.assertIn("Preview of 1 inventory", page.text)
        token = re.search(r'name="token" value="([^"]+)', page.text)[1]
        self.assertEqual(self.post("/imports/commit", data={"token": token}).status_code, 302)
        with closing(connect_db(self.database)) as conn:
            copy = conn.execute("SELECT shelf, status FROM book_copies WHERE accession = 'BOOK-1-001'").fetchone()
        self.assertEqual((copy["shelf"], copy["status"]), ("B-12", "available"))

    def test_branch_access_restricts_librarian_inventory(self):
        self.add_book_and_members()
        with closing(connect_db(self.database)) as conn, conn:
            conn.execute("INSERT INTO branches (code, name, campus) VALUES ('WEST', 'West library', '')")
            conn.execute(
                "INSERT INTO staff_branch_access (staff_id, branch_id, can_view, can_edit) VALUES (1, 1, 1, 1)"
            )
            conn.execute("UPDATE users SET role = 'librarian' WHERE user_id = 1")
        response = self.client.get("/branches")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("West library", response.text)

    def test_permission_screen_updates_permissions_and_branch_access(self):
        with closing(connect_db(self.database)) as conn, conn:
            conn.execute("INSERT INTO branches (code, name, campus) VALUES ('WEST', 'West library', '')")
        page = self.client.get("/staff/permissions")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Functional permissions", page.text)
        self.assertEqual(self.post("/staff/1/permissions", data={"permissions": "reports"}).status_code, 302)
        self.assertEqual(
            self.post("/staff/1/branch-access", data={"branch_view": "2", "branch_edit": "2"}).status_code,
            302,
        )
        with closing(connect_db(self.database)) as conn:
            self.assertEqual(conn.execute("SELECT permission FROM staff_permissions WHERE staff_id = 1").fetchone()[0], "reports")
            access = conn.execute("SELECT branch_id, can_edit FROM staff_branch_access WHERE staff_id = 1").fetchone()
        self.assertEqual((access["branch_id"], access["can_edit"]), (2, 1))

    def test_permission_templates_can_be_created_and_applied(self):
        self.assertEqual(self.client.get("/staff/permissions").status_code, 200)
        created = self.post(
            "/staff/permission-templates",
            data={"name": "Desk lead", "description": "Circulation and reports", "permissions": ["circulation", "reports"]},
        )
        self.assertEqual(created.status_code, 302, created.text)
        with closing(connect_db(self.database)) as conn:
            template = conn.execute("SELECT * FROM permission_templates WHERE name = 'Desk lead'").fetchone()
            self.assertIsNotNone(template)
            template_id = template["template_id"]
        applied = self.post("/staff/1/apply-permission-template", data={"template_id": template_id})
        self.assertEqual(applied.status_code, 302, applied.text)
        with closing(connect_db(self.database)) as conn:
            self.assertEqual(conn.execute("SELECT permission_template_id FROM users WHERE user_id = 1").fetchone()[0], template_id)
            permissions = {row["permission"] for row in conn.execute("SELECT permission FROM staff_permissions WHERE staff_id = 1")}
        self.assertEqual(permissions, {"circulation", "reports"})

    def test_member_can_request_account_deletion_for_staff_review(self):
        self.add_book_and_members()
        reader, csrf = self.member_client(1)
        requested = reader.post(
            "/member/account-deletion",
            data={"csrf_token": csrf, "confirmation": "DELETE MY ACCOUNT", "reason": "No longer enrolled"},
        )
        self.assertEqual(requested.status_code, 302, requested.text)
        self.assertIn("awaiting library review", reader.get("/member/profile").text)
        queue = self.client.get("/members/privacy/deletion-requests")
        self.assertEqual(queue.status_code, 200)
        with closing(connect_db(self.database)) as conn:
            deletion = conn.execute("SELECT * FROM member_deletion_requests WHERE member_id = 1").fetchone()
            request_id = deletion["request_id"]
            self.assertEqual(deletion["status"], "pending")
        approved = self.post(f"/members/privacy/deletion-requests/{request_id}/approve", data={"review_note": "Approved"})
        self.assertEqual(approved.status_code, 302, approved.text)
        with closing(connect_db(self.database)) as conn:
            deletion = conn.execute("SELECT status FROM member_deletion_requests WHERE request_id = ?", (request_id,)).fetchone()
            member = conn.execute("SELECT active, anonymized_at FROM members WHERE member_id = 1").fetchone()
        self.assertEqual(deletion["status"], "completed")
        self.assertEqual(member["active"], 0)
        self.assertIsNotNone(member["anonymized_at"])

    def test_pwa_shell_and_idempotent_offline_circulation_replay(self):
        manifest = self.client.get("/manifest.webmanifest")
        self.assertEqual(manifest.status_code, 200)
        self.assertEqual(manifest.json["display"], "standalone")
        manifest.close()
        worker = self.client.get("/service-worker.js")
        self.assertEqual(worker.status_code, 200)
        self.assertEqual(worker.headers["Service-Worker-Allowed"], "/")
        worker.close()
        self.add_book_and_members()
        request_id = "offline-checkout-request-001"
        first = self.post("/borrow", json={"member_id": 1, "accession": "BOOK-1-001", "client_request_id": request_id})
        self.assertEqual(first.status_code, 201, first.text)
        replay = self.post("/borrow", json={"member_id": 1, "accession": "BOOK-1-001", "client_request_id": request_id})
        self.assertEqual(replay.status_code, 201, replay.text)
        self.assertEqual(replay.json["borrow_id"], first.json["borrow_id"])
        with closing(connect_db(self.database)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM borrowing WHERE member_id = 1").fetchone()[0], 1)
        return_id = "offline-return-request-001"
        returned = self.post("/return", json={"borrow_id": first.json["borrow_id"], "client_request_id": return_id})
        self.assertEqual(returned.status_code, 200, returned.text)
        return_replay = self.post("/return", json={"borrow_id": first.json["borrow_id"], "client_request_id": return_id})
        self.assertEqual(return_replay.status_code, 200, return_replay.text)
        self.assertEqual(return_replay.json["return_date"], returned.json["return_date"])

    def test_school_ids_expiry_and_deactivation_preserve_loans(self):
        self.add_book_and_members()
        fields = {"name": "Student", "institution_id": "001A", "member_type": "student",
                  "class_name": "10", "section": "B", "department": "Science"}
        member_id = self.post("/addmember", data=fields).json["member_id"]
        self.assertEqual(self.post("/addmember", data={**fields, "institution_id": "001a"}).status_code, 400)
        self.assertIn("001A", self.client.get(f"/members/{member_id}/edit").text)
        result = self.post("/borrow", json={"institution_id": "001a", "accession": "BOOK-1-001"})
        self.assertEqual(result.status_code, 201, result.text)
        self.assertEqual(self.post(f"/members/{member_id}/activation", data={"active": "0"}).status_code, 302)
        self.assertEqual(self.post("/borrow", json={"member_id": member_id, "accession": "BOOK-1-002"}).status_code, 409)
        self.assertEqual(self.post("/return", json={"borrow_id": result.json["borrow_id"]}).status_code, 200)
        self.assertEqual(self.post(f"/members/{member_id}/activation", data={"active": "1"}).status_code, 302)
        self.assertEqual(self.post(f"/members/{member_id}/edit", data={**fields, "expires_on": "2000-01-01"}).status_code, 302)
        self.assertEqual(self.post("/borrow", json={"member_id": member_id, "accession": "BOOK-1-002"}).status_code, 409)


    def test_backup_and_restore_keep_the_snapshot_and_refuse_overwrite(self):
        self.add_book_and_members()
        before = self.post("/borrow", json={"member_id": 1, "book_id": 1})
        self.assertEqual(before.status_code, 201)
        snapshot = self.database.with_name("snapshot.db")
        recovered = self.database.with_name("recovered.db")
        write_snapshot(self.database, snapshot)
        self.post("/return", json={"borrow_id": before.json["borrow_id"]})
        write_snapshot(snapshot, recovered)
        with closing(connect_db(recovered)) as conn:
            loan = conn.execute("SELECT return_date FROM borrowing").fetchone()
            self.assertIsNone(loan["return_date"])
            self.assertEqual(conn.execute("SELECT status FROM book_copies WHERE copy_id = 1").fetchone()[0], "loaned")
        with self.assertRaises(FileExistsError):
            write_snapshot(snapshot, self.database)
        with self.assertRaises(FileExistsError):
            write_snapshot(snapshot, recovered)

    def test_staff_backup_ui_creates_and_stages_verified_snapshot(self):
        self.add_book_and_members()
        backup_dir = self.database.parent / "ui-backups"
        app.config["BACKUP_DIRECTORY"] = backup_dir
        self.addCleanup(lambda: app.config.pop("BACKUP_DIRECTORY", None))
        self.assertEqual(self.client.get("/staff/backups").status_code, 200)
        created = self.post("/staff/backups", data={"action": "backup"})
        self.assertEqual(created.status_code, 200)
        self.assertIn("Backup created", created.text)
        backup = next(backup_dir.glob("library-*.sqlite3"))
        rejected = self.post("/staff/backups/restore", data={"filename": backup.name, "confirmation": "NO"})
        self.assertEqual(rejected.status_code, 400)
        staged = self.post("/staff/backups/restore", data={"filename": backup.name, "confirmation": "RESTORE"})
        self.assertEqual(staged.status_code, 200)
        self.assertIn("live database was not replaced", staged.text)
        self.assertTrue(list((backup_dir / "restored").glob("*.sqlite3")))

    def test_staff_system_health_dashboard_reports_preflight(self):
        page = self.client.get("/staff/system-health")
        self.assertEqual(page.status_code, 200)
        self.assertIn("System health", page.text)
        self.assertIn("Database", page.text)
        self.assertIn("Preflight checks", page.text)

    def test_public_health_and_protected_chart(self):
        client = app.test_client()
        self.assertEqual(client.get("/healthz").status_code, 204)
        self.assertEqual(client.get("/generate_chart").status_code, 401)
        chart = self.client.get("/generate_chart")
        self.assertEqual(chart.mimetype, "image/png")
        self.assertTrue(chart.data.startswith(b"\x89PNG"))

    def test_catalog_shows_multi_branch_availability_map(self):
        self.add_book_and_members()
        with closing(connect_db(self.database)) as conn, conn:
            conn.execute("INSERT INTO branches (code, name, campus) VALUES ('WEST', 'West library', 'West campus')")
            conn.execute("UPDATE book_copies SET branch_id = 2 WHERE copy_id = 2")
        page = self.client.get("/catalog/availability/1")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Where to find this title", page.text)
        self.assertIn("West library", page.text)
        self.assertIn("West campus", page.text)
        self.assertIn('data-branch-id="1"', page.text)

    def test_global_search_command_palette_is_staff_scoped(self):
        visitor = app.test_client()
        self.assertEqual(visitor.get("/api/global-search?q=sample").status_code, 401)
        self.add_book_and_members()

        short_query = self.client.get("/api/global-search?q=s")
        self.assertEqual(short_query.status_code, 200)
        self.assertEqual(short_query.json["results"], [])

        book_results = self.client.get("/api/global-search?q=sample")
        self.assertEqual(book_results.status_code, 200)
        self.assertEqual(book_results.json["results"][0]["kind"], "book")
        self.assertIn("/catalog/availability/1", book_results.json["results"][0]["url"])

        member_results = self.client.get("/api/global-search?q=one")
        self.assertEqual(member_results.status_code, 200)
        self.assertEqual(member_results.json["results"][0]["kind"], "member")
        self.assertIn("/members/1/edit", member_results.json["results"][0]["url"])

        dashboard = self.client.get("/index")
        self.assertIn('data-command-open', dashboard.text)
        self.assertIn('id="command-palette"', dashboard.text)
        self.assertIn("command-palette.css", dashboard.text)
        self.assertIn("command-palette.js", dashboard.text)

    def test_staff_task_inbox_supports_creation_assignment_and_completion(self):
        visitor = app.test_client()
        self.assertEqual(visitor.get("/staff/tasks", headers={"Accept": "text/html"}).status_code, 302)

        inbox = self.client.get("/staff/tasks")
        self.assertEqual(inbox.status_code, 200)
        self.assertIn("Staff task inbox", inbox.text)
        self.assertIn("Task inbox", inbox.text)

        created = self.post(
            "/staff/tasks",
            data={
                "title": "Check missing copy records",
                "description": "Review the accession list before the next stocktake.",
                "priority": "high",
                "due_at": "2030-04-20T10:30",
                "assigned_staff_id": "",
            },
        )
        self.assertEqual(created.status_code, 302)
        with closing(connect_db(self.database)) as conn:
            task = conn.execute(
                "SELECT task_id, status, priority, assigned_staff_id FROM staff_tasks WHERE title = ?",
                ("Check missing copy records",),
            ).fetchone()
        self.assertEqual((task["status"], task["priority"], task["assigned_staff_id"]), ("open", "high", None))
        self.assertIn("Check missing copy records", self.client.get("/staff/tasks").text)

        claimed = self.post(f"/staff/tasks/{task['task_id']}/claim")
        self.assertEqual(claimed.status_code, 302)
        with closing(connect_db(self.database)) as conn:
            assigned = conn.execute(
                "SELECT assigned_staff_id FROM staff_tasks WHERE task_id = ?", (task["task_id"],)
            ).fetchone()[0]
        self.assertEqual(assigned, 1)

        completed = self.post(
            f"/staff/tasks/{task['task_id']}/status", data={"status": "completed"}
        )
        self.assertEqual(completed.status_code, 302)
        with closing(connect_db(self.database)) as conn:
            final = conn.execute(
                "SELECT status, completed_by, completed_at FROM staff_tasks WHERE task_id = ?",
                (task["task_id"],),
            ).fetchone()
        self.assertEqual(final["status"], "completed")
        self.assertEqual(final["completed_by"], 1)
        self.assertIsNotNone(final["completed_at"])
        self.assertEqual(self.client.get("/staff/tasks?status=completed").status_code, 200)

    def test_dashboard_analytics_returns_chart_data(self):
        self.add_book_and_members()
        self.assertEqual(self.post("/borrow", json={"member_id": 1, "book_id": 1}).status_code, 201)
        page = self.client.get("/dashboard/analytics")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Dashboard analytics", page.text)
        self.assertIn("analytics-live-toggle", page.text)
        self.assertIn("analytics-refresh", page.text)
        analytics_response = self.client.get("/static/analytics.js")
        try:
            analytics_script = analytics_response.get_data(as_text=True)
        finally:
            analytics_response.close()
        self.assertIn("setInterval", analytics_script)
        response = self.client.get("/api/dashboard/analytics")
        self.assertEqual(response.status_code, 200)
        payload = response.json
        self.assertEqual(payload["summary"]["borrowed_books"], 1)
        self.assertEqual(payload["monthly_loans"]["values"], [1])
        self.assertIn("Sample", payload["top_titles"]["labels"])

    def test_advanced_circulation_analytics_reports_utilization_and_segments(self):
        self.add_book_and_members()
        self.assertEqual(self.post("/borrow", json={"member_id": 1, "book_id": 1}).status_code, 201)
        response = self.client.get("/api/dashboard/analytics")
        self.assertEqual(response.status_code, 200, response.text)
        advanced = response.json["advanced"]
        self.assertIn("loan_duration_days_avg", advanced)
        self.assertGreater(advanced["copy_utilization"], 0)
        self.assertEqual(advanced["branch_circulation"][0]["count"], 1)
        self.assertEqual(advanced["member_type_circulation"][0]["label"], "general")
        self.assertEqual(advanced["overdue_members"], [])
        self.assertIn("Average loan length", self.client.get("/dashboard/analytics").text)

    def test_final_audit_indexes_cover_dashboard_queries(self):
        with closing(connect_db(self.database)) as conn:
            indexes = {
                row["name"]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")
            }
        self.assertTrue({
            "borrowing_active_due",
            "borrowing_activity_date",
            "reservations_by_status_branch",
        }.issubset(indexes))

    def test_staff_navigation_has_responsive_accessible_toggle(self):
        page = self.client.get("/index")
        self.assertEqual(page.status_code, 200)
        self.assertIn('aria-controls="staff-nav-links"', page.text)
        self.assertIn('data-staff-nav-toggle', page.text)
        self.assertIn('href="#main-content"', page.text)
        self.assertIn('id="main-content"', page.text)
        self.assertIn("staff-nav.css", page.text)
        self.assertIn("staff-nav.js", page.text)

    def test_staff_locale_and_timezone_preferences(self):
        page = self.client.get("/staff/preferences")
        self.assertEqual(page.status_code, 200)
        response = self.post("/staff/preferences", data={"locale": "hi", "timezone": "Asia/Kolkata"})
        self.assertEqual(response.status_code, 302)
        page = self.client.get("/index")
        self.assertIn("ऑनलाइन कैटलॉग", page.text)
        with closing(connect_db(self.database)) as conn:
            staff = conn.execute("SELECT locale, timezone FROM users WHERE user_id = 1").fetchone()
        self.assertEqual((staff["locale"], staff["timezone"]), ("hi", "Asia/Kolkata"))
        invalid = self.post("/staff/preferences", data={"locale": "fr", "timezone": "Mars/Olympus"})
        self.assertEqual(invalid.status_code, 400)

    def test_admin_can_update_institution_branding(self):
        self.assertEqual(self.client.get("/branding").status_code, 200)
        response = self.post("/branding", data={
            "name": "Campus Library", "logo_url": "https://cdn.example.test/logo.svg",
            "primary_color": "#123ABC", "accent_color": "#F0A000",
        })
        self.assertEqual(response.status_code, 302)
        page = self.client.get("/index")
        self.assertIn("Campus Library", page.text)
        self.assertIn("--library-primary: #123ABC", page.text)
        invalid = self.post("/branding", data={
            "name": "Campus Library", "logo_url": "http://example.test/logo.svg",
            "primary_color": "red", "accent_color": "#F0A000",
        })
        self.assertEqual(invalid.status_code, 400)

    def test_barcode_scan_and_print(self):
        self.add_book_and_members()
        self.assertIn("LIB-C-1", self.client.get("/labels?book_id=1").text)
        batch = self.client.get("/labels?kind=copy&start_id=1&end_id=2&batch_size=48")
        self.assertIn("Generate batch", batch.text)
        self.assertIn("LIB-C-2", batch.text)
        self.assertIn("LIB-M-1", self.client.get("/labels?kind=member&item=1").text)
        self.assertEqual(self.client.get("/labels/copy/1.svg").mimetype, "image/svg+xml")
        qr = self.client.get("/labels/copy/1.qr.svg")
        self.assertEqual(qr.status_code, 200)
        self.assertEqual(qr.mimetype, "image/svg+xml")
        self.assertIn("svg", qr.text)
        invalid = self.post("/borrow", json={"member_label": "LIB-C-1", "copy_label": "LIB-C-1"})
        self.assertEqual(invalid.status_code, 400)
        checkout = self.post("/borrow", json={"member_label": "LIB-M-1", "copy_label": "LIB-C-1"})
        self.assertEqual(checkout.status_code, 201, checkout.text)
        self.assertEqual(self.post("/return", json={"copy_label": "LIB-C-1"}).status_code, 200)

    def test_staff_circulation_pages_expose_camera_scanner_controls(self):
        borrow = self.client.get("/borrow")
        returned = self.client.get("/return")
        for page in (borrow, returned):
            self.assertEqual(page.status_code, 200)
            self.assertIn("data-camera-scan", page.text)
            self.assertIn("camera-scanner.js", page.text)
            self.assertIn("camera-scanner.css", page.text)

    def test_circulation_kiosk_is_protected_and_ready_for_checkout_and_return(self):
        visitor = app.test_client()
        self.assertEqual(visitor.get("/circulation/kiosk", headers={"Accept": "text/html"}).status_code, 302)
        page = self.client.get("/circulation/kiosk")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Circulation kiosk", page.text)
        self.assertIn('data-kiosk-checkout', page.text)
        self.assertIn('data-kiosk-return', page.text)
        self.assertIn("kiosk.js", page.text)
        self.assertIn("camera-scanner.js", page.text)
        self.assertIn("Enter fullscreen", page.text)

        self.add_book_and_members()
        checkout = self.post("/borrow", json={"member_id": 1, "accession": "BOOK-1-001"})
        self.assertEqual(checkout.status_code, 201, checkout.text)
        returned = self.post("/return", json={"accession": "BOOK-1-001"})
        self.assertEqual(returned.status_code, 200, returned.text)

    def test_overdue_reminders_track_and_deduplicate_delivery(self):
        self.add_book_and_members()
        first = self.post("/borrow", json={"member_id": 1, "book_id": 1}).json["borrow_id"]
        second = self.post("/borrow", json={"member_id": 2, "book_id": 1}).json["borrow_id"]
        today = date.today()
        with closing(connect_db(self.database)) as conn, conn:
            conn.execute("UPDATE borrowing SET due_date = ? WHERE borrow_id = ?", ((today - timedelta(days=1)).isoformat(), first))
            conn.execute("UPDATE borrowing SET due_date = ? WHERE borrow_id = ?", (today.isoformat(), second))
        self.assertEqual(self.post("/overdue/settings", data={"due_lead_days": 0, "overdue_repeat_days": 7}).status_code, 302)
        self.assertIn("one@example.test", self.client.get("/overdue").text)
        with patch("backend.library_app.routes.reminders.send_email") as send:
            self.assertEqual(deliver_reminders(self.database, today, send), (2, 0))
            self.assertEqual(deliver_reminders(self.database, today, send), (0, 0))
            self.assertEqual({args.args[0] for args in send.call_args_list}, {"one@example.test", "two@example.test"})

    def test_admin_can_customize_notification_templates_with_safe_placeholders(self):
        page = self.client.get("/overdue/templates")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Email templates", page.text)
        self.assertIn("{accession}", page.text)
        saved = self.post("/overdue/templates/hold_ready", data={
            "subject": "Pickup ready for {title}",
            "body": "Hello {name}, collect {title} at {branch}. Copy {accession} is held until {expires_at}.",
        })
        self.assertEqual(saved.status_code, 302)
        self.assertIn("saved=1", saved.location)
        with closing(connect_db(self.database)) as conn:
            row = conn.execute(
                "SELECT subject_template, body_template FROM notification_templates WHERE kind = 'hold_ready'"
            ).fetchone()
        self.assertEqual(row["subject_template"], "Pickup ready for {title}")
        self.assertIn("{accession}", row["body_template"])
        rejected = self.post("/overdue/templates/hold_ready", data={
            "subject": "Unsafe {unknown}", "body": "Hello {name}",
        })
        self.assertEqual(rejected.status_code, 302)
        self.assertIn("invalid=1", rejected.location)

    def test_admin_can_send_consent_aware_sms_and_whatsapp_campaigns(self):
        with closing(connect_db(self.database)) as conn, conn:
            conn.executemany(
                "INSERT INTO members (name, email, phone, member_type, class_name, department) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    ("SMS Reader", "sms@example.test", "+919876543210", "student", "BCA", "Science"),
                    ("WhatsApp Reader", "whatsapp@example.test", "+919876543211", "student", "BCA", "Science"),
                ),
            )
            conn.executemany(
                "INSERT INTO member_notification_preferences (member_id, sms_enabled, whatsapp_enabled) VALUES (?, 1, 1)",
                ((1,), (2,)),
            )
        page = self.client.get("/campaigns")
        self.assertEqual(page.status_code, 200)
        self.assertIn("SMS &amp; WhatsApp campaigns", page.text)
        with patch("backend.library_app.routes.reminders.send_message", return_value="message-id") as send:
            sms = self.post("/campaigns", data={
                "name": "Exam week SMS", "channel": "sms", "audience_type": "all",
                "audience_value": "", "message": "The library has extended hours this week.",
            })
            self.assertEqual(sms.status_code, 302)
            whatsapp = self.post("/campaigns", data={
                "name": "Science WhatsApp", "channel": "whatsapp", "audience_type": "department",
                "audience_value": "Science", "message": "Science reading list update.",
            })
            self.assertEqual(whatsapp.status_code, 302)
            self.assertEqual(send.call_count, 4)
            self.assertEqual({call.args[2] for call in send.call_args_list}, {"sms", "whatsapp"})
        with closing(connect_db(self.database)) as conn:
            campaigns = conn.execute(
                "SELECT name, channel, status, recipient_count, delivered_count FROM notification_campaigns ORDER BY campaign_id"
            ).fetchall()
        self.assertEqual([(row["name"], row["channel"], row["status"], row["recipient_count"], row["delivered_count"]) for row in campaigns], [
            ("Exam week SMS", "sms", "sent", 2, 2),
            ("Science WhatsApp", "whatsapp", "sent", 2, 2),
        ])

    def test_overdue_escalation_rules_trigger_once_and_repeat_on_schedule(self):
        self.add_book_and_members()
        loan = self.post("/borrow", json={"member_id": 1, "book_id": 1}).json["borrow_id"]
        today = date.today()
        with closing(connect_db(self.database)) as conn, conn:
            conn.execute("UPDATE borrowing SET due_date = ? WHERE borrow_id = ?", ((today - timedelta(days=2)).isoformat(), loan))
        self.assertEqual(self.client.get("/overdue/escalations").status_code, 200)
        created = self.post("/overdue/escalations", data={
            "name": "Service desk escalation", "min_days_overdue": "2", "repeat_days": "3",
            "recipient_email": "desk@example.test",
        })
        self.assertEqual(created.status_code, 302)
        with patch("backend.library_app.routes.reminders.send_email") as send:
            self.assertEqual(deliver_reminders(self.database, today, send), (0, 0))
            self.assertEqual(send.call_count, 1)
            self.assertEqual(deliver_reminders(self.database, today, send), (0, 0))
            self.assertEqual(send.call_count, 1)
            self.assertEqual(deliver_reminders(self.database, today + timedelta(days=3), send), (0, 0))
            self.assertEqual(send.call_count, 2)
            self.assertIn("Days overdue: 2", send.call_args_list[0].args[2])
            self.assertIn("Days overdue: 5", send.call_args_list[1].args[2])
        with closing(connect_db(self.database)) as conn:
            deliveries = conn.execute(
                "SELECT status, period FROM overdue_escalation_deliveries ORDER BY period"
            ).fetchall()
        self.assertEqual([(row["status"], row["period"]) for row in deliveries], [("sent", 0), ("sent", 1)])

    def test_staff_audit_keeps_fines_and_lost_copies_out_of_circulation(self):
        self.add_book_and_members()
        loan = self.post("/borrow", json={"member_id": 1, "book_id": 1}).json["borrow_id"]
        self.assertEqual(self.post("/copies/1/lost", data={"reason": "Inventory confirmed missing"}).status_code, 302)
        with closing(connect_db(self.database)) as conn, conn:
            conn.execute(
                "UPDATE borrowing SET due_date = ?, daily_fee_cents = 100 WHERE borrow_id = ?",
                ((date.today() - timedelta(days=2)).isoformat(), loan),
            )
        self.assertEqual(self.post("/return", json={"borrow_id": loan}).json["late_fee"], 2)
        self.assertEqual(self.post(f"/loans/{loan}/waive-fine", data={"reason": "Approved correction"}).status_code, 302)
        self.assertEqual(self.post(f"/loans/{loan}/waive-fine", data={"reason": "Retry"}).status_code, 409)
        self.assertEqual(self.client.get("/feehistory").json[0]["waived"], 1)
        self.assertEqual(self.client.get("/feehistory").json[0]["fees"], 2)
        self.assertEqual(self.client.get("/books").json[0]["availableCopies"], 1)
        page = self.client.get("/staff/audit").text
        for entry in ("Checked out", "Returned", "Inventory confirmed missing", "Approved correction", "Admin"):
            self.assertIn(entry, page)
        filtered = self.client.get("/staff/audit", query_string={"q": "Approved correction"})
        self.assertEqual(filtered.status_code, 200)
        self.assertIn("Approved correction", filtered.text)
        self.assertNotIn("Inventory confirmed missing", filtered.text)
        by_record = self.client.get("/staff/audit", query_string={"record_id": str(loan)})
        self.assertEqual(by_record.status_code, 200)
        self.assertIn("matching event", by_record.text)
        self.assertIn("Approved correction", by_record.text)
        exported = self.client.get("/staff/audit/export", query_string={"kind": "fine"})
        self.assertEqual(exported.status_code, 200)
        self.assertEqual(exported.mimetype, "text/csv")
        self.assertIn("Approved correction", exported.text)
        self.assertNotIn("Inventory confirmed missing", exported.text)

    def test_member_email_preferences_control_reminders(self):
        self.add_book_and_members()
        first = self.post("/borrow", json={"member_id": 1, "book_id": 1}).json["borrow_id"]
        second = self.post("/borrow", json={"member_id": 2, "book_id": 1}).json["borrow_id"]
        today = date.today()
        with closing(connect_db(self.database)) as conn, conn:
            conn.execute("UPDATE borrowing SET due_date = ? WHERE borrow_id IN (?, ?)", ((today - timedelta(days=1)).isoformat(), first, second))
        self.assertEqual(self.post("/overdue/settings", data={"due_lead_days": 0, "overdue_repeat_days": 7}).status_code, 302)
        reader, csrf = self.member_client(1)
        self.assertEqual(reader.get("/member/notifications").status_code, 200)
        self.assertEqual(reader.post("/member/notifications", data={"csrf_token": csrf, "email_due_soon": "on", "email_hold_ready": "on"}).status_code, 302)
        with patch("backend.library_app.routes.reminders.send_email") as send:
            self.assertEqual(deliver_reminders(self.database, today, send), (1, 0))
            self.assertEqual(send.call_args.args[0], "two@example.test")

    def test_sms_reminder_uses_member_phone_and_channel_log(self):
        self.add_book_and_members()
        loan = self.post("/borrow", json={"member_id": 1, "book_id": 1}).json["borrow_id"]
        today = date.today()
        with closing(connect_db(self.database)) as conn, conn:
            conn.execute("UPDATE members SET phone = ?, email = '' WHERE member_id = 1", ("+919876543210",))
            conn.execute("UPDATE borrowing SET due_date = ? WHERE borrow_id = ?", ((today - timedelta(days=1)).isoformat(), loan))
            conn.execute("INSERT INTO member_notification_preferences (member_id, sms_enabled) VALUES (?, 1)", (1,))
        self.assertEqual(self.post("/overdue/settings", data={"due_lead_days": 0, "overdue_repeat_days": 7}).status_code, 302)
        with patch("backend.library_app.routes.reminders.send_message") as send:
            self.assertEqual(deliver_reminders(self.database, today), (1, 0))
            self.assertEqual(send.call_args.args[:2], ("+919876543210", "Library reminder - overdue\n\nHello One,\n\nYour loan for Sample was due on " + (today - timedelta(days=1)).isoformat() + "."))
        with closing(connect_db(self.database)) as conn:
            log = conn.execute("SELECT channel, status FROM notification_delivery_log ORDER BY log_id DESC LIMIT 1").fetchone()
        self.assertEqual((log["channel"], log["status"]), ("sms", "sent"))

    def test_webhook_events_are_signed_and_delivered(self):
        self.assertEqual(self.post("/webhooks", data={
            "url": "https://hooks.example.test/library", "secret": "webhook-test-secret",
            "events": "loan.checked_out",
        }).status_code, 200)
        self.add_book_and_members()
        self.assertEqual(self.post("/borrow", json={"member_id": 1, "book_id": 1}).status_code, 201)
        with closing(connect_db(self.database)) as conn:
            queued = conn.execute("SELECT * FROM webhook_deliveries").fetchone()
        self.assertEqual(queued["status"], "queued")

        class Response:
            status = 202
            def __enter__(self): return self
            def __exit__(self, *args): return False

        from backend.library_app.workers.webhooks import run_webhook_deliveries
        with patch("backend.library_app.workers.webhooks.urlopen", return_value=Response()) as send:
            self.assertEqual(run_webhook_deliveries(self.database), (1, 0))
        request = send.call_args.args[0]
        self.assertEqual(request.headers["X-library-event"], "loan.checked_out")
        self.assertTrue(request.headers["X-library-signature"].startswith("sha256="))
        with closing(connect_db(self.database)) as conn:
            self.assertEqual(conn.execute("SELECT status FROM webhook_deliveries").fetchone()[0], "sent")

    def test_queue_health_reports_database_fallback_without_redis(self):
        response = app.test_client().get("/queuez")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["queue"], {"configured": False, "available": False})

    def test_redis_job_queue_serializes_payloads(self):
        from backend.library_app.queue import RedisJobQueue

        class FakeRedis:
            def __init__(self): self.values = []
            def lpush(self, name, value): self.values.append((name, value)); return len(self.values)
            def rpop(self, name): return self.values.pop(0)[1] if self.values else None
            def ping(self): return True

        queue = RedisJobQueue(client=FakeRedis())
        self.assertEqual(queue.enqueue("exports", {"job_id": 7}), 1)
        self.assertEqual(queue.dequeue("exports"), {"job_id": 7})

    def test_passkey_and_alert_management_surfaces_are_protected(self):
        self.assertEqual(self.client.get("/staff/passkeys").status_code, 200)
        self.assertIn("Register this device", self.client.get("/staff/passkeys").text)
        self.assertEqual(self.client.post("/passkey/options").status_code, 503)
        self.assertEqual(self.client.get("/alerts").status_code, 200)
        from backend.library_app.services.alerts import record_alert
        with closing(connect_db(self.database)) as conn, conn:
            alert_id = record_alert(conn, "deployment", "warning", "Redis is unavailable", {"component": "queue"})
        self.assertIn("Redis is unavailable", self.client.get("/alerts").text)
        self.assertEqual(self.post(f"/alerts/{alert_id}/acknowledge").status_code, 302)
        with closing(connect_db(self.database)) as conn:
            self.assertIsNotNone(conn.execute("SELECT acknowledged_at FROM system_alerts WHERE alert_id = ?", (alert_id,)).fetchone()[0])

    def test_staff_mfa_management_enables_and_disables_totp(self):
        self.assertEqual(self.client.get("/staff/mfa").status_code, 200)
        setup = self.client.get("/staff/mfa/setup")
        self.assertEqual(setup.status_code, 200)
        from backend.library_app.security_mfa import _code
        response = self.client.post(
            "/staff/mfa/setup",
            json={"code": _code(setup.json["secret"])},
            headers={"X-CSRF-Token": self.token},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("MFA enabled", self.client.get("/staff/mfa").text)
        disabled = self.client.post(
            "/staff/mfa/disable",
            json={"password": "long-demo-password"},
            headers={"X-CSRF-Token": self.token},
        )
        self.assertEqual(disabled.status_code, 200, disabled.text)
        with closing(connect_db(self.database)) as conn:
            account = conn.execute("SELECT mfa_enabled, mfa_secret FROM users WHERE user_id = 1").fetchone()
            self.assertEqual(account["mfa_enabled"], 0)
            self.assertIsNone(account["mfa_secret"])

    def test_sso_role_mapping_accepts_configured_claim_values(self):
        from backend.library_app.routes.integration import mapped_role
        with app.app_context(), patch.dict(app.config, {"INSTITUTION_ROLE_CLAIM": "groups", "INSTITUTION_ROLE_MAP": {"library-admin": "admin"}}):
            self.assertEqual(mapped_role({"groups": ["library-admin"]}), "admin")
            self.assertIsNone(mapped_role({"groups": ["unknown"]}))

    def test_deployment_preflight_reports_ready_and_production_failures(self):
        self.assertEqual(self.client.get("/preflight").status_code, 200)
        response = self.client.get("/healthz")
        self.assertEqual(response.headers["Cross-Origin-Opener-Policy"], "same-origin")
        self.assertEqual(response.headers["Cross-Origin-Resource-Policy"], "same-origin")
        self.assertEqual(response.headers["X-Permitted-Cross-Domain-Policies"], "none")
        from backend.library_app.services.preflight import run_preflight
        result = run_preflight({**app.config, "ENVIRONMENT": "production", "SECRET_KEY": "short", "SESSION_COOKIE_SECURE": False, "WEBAUTHN_ORIGIN": "http://localhost:8000"})
        self.assertEqual(result["status"], "not_ready")
        failed = {item["name"] for item in result["checks"] if not item["ok"]}
        self.assertTrue({"secret_key", "secure_cookie", "backup_key", "webauthn_origin", "trusted_hosts"}.issubset(failed))

    def test_admin_can_manage_institution_workspaces(self):
        page = self.client.get("/staff/institutions")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Institution workspaces", page.text)
        created = self.post(
            "/staff/institutions",
            data={"code": "north-campus", "name": "North Campus", "locale": "en", "timezone": "Asia/Kolkata"},
        )
        self.assertEqual(created.status_code, 302, created.text)
        with closing(connect_db(self.database)) as conn:
            tenant = conn.execute("SELECT * FROM institutions WHERE code = 'north-campus'").fetchone()
            self.assertEqual(tenant["name"], "North Campus")
            self.assertEqual(tenant["active"], 0)
            institution_id = tenant["institution_id"]
        toggled = self.post(f"/staff/institutions/{institution_id}/toggle")
        self.assertEqual(toggled.status_code, 302)
        with closing(connect_db(self.database)) as conn:
            self.assertEqual(conn.execute("SELECT active FROM institutions WHERE code = 'north-campus'").fetchone()[0], 1)

    def test_production_server_blocks_failed_preflight(self):
        from backend.library_app.serve import production_preflight_error
        failed_result = {
            "checks": [{"name": "secret_key", "ok": False, "blocking": True, "message": "missing"}]
        }
        with patch("backend.library_app.serve.run_preflight", return_value=failed_result):
            message = production_preflight_error({"ENVIRONMENT": "production"})
        self.assertEqual(message, "Production preflight failed: secret_key: missing")
        self.assertIsNone(production_preflight_error({"ENVIRONMENT": "development"}))

    def test_online_catalog_shows_public_metadata_and_shelf_only(self):
        self.add_book_and_members()
        self.assertEqual(self.post("/books/1/metadata", data={"isbn": "978-0-14-032872-1", "subject": "Science"}).status_code, 302)
        self.post("/copies/1/shelf", data={"shelf": "B-12"})
        visitor = app.test_client()
        for query in ("Sample", "Author", "Science", "978-0-14-032872-1"):
            page = visitor.get("/catalog", query_string={"q": query}).text
            self.assertIn("Sample", page)
            self.assertIn("B-12", page)
            self.assertIn("2 available", page)
            self.assertIn("Availability", page)
            self.assertIn("Browse branches", page)
            self.assertNotIn("one@example.test", page)
        self.assertEqual(visitor.post("/books/1/metadata", data={"subject": "Changed"}).status_code, 401)

    def member_client(self, member_id):
        self.assertEqual(self.post(f"/members/{member_id}/portal-password", data={"password": "member-example-password"}).status_code, 302)
        reader = app.test_client()
        login = reader.get("/member/sign-in").text
        csrf = re.search(r'name="csrf_token" value="([^"]+)', login)[1]
        response = reader.post("/member/sign-in", data={
            "csrf_token": csrf, "kind": "library", "identity": str(member_id), "password": "member-example-password"
        })
        self.assertEqual(response.status_code, 302, response.text)
        page = reader.get("/member").text
        return reader, re.search(r'name="csrf_token" value="([^"]+)', page)[1]

    def test_member_portal_isolates_loans_and_allows_eligible_renewal(self):
        self.add_book_and_members()
        one = self.post("/borrow", json={"member_id": 1, "book_id": 1}).json["borrow_id"]
        two = self.post("/borrow", json={"member_id": 2, "book_id": 1}).json["borrow_id"]
        reader, csrf = self.member_client(1)
        page = reader.get("/member").text
        self.assertIn("Borrowing limits", page)
        self.assertIn("1 of 5", page)
        self.assertIn(f"/member/loans/{one}/renew", page)
        self.assertNotIn(f"/member/loans/{two}/renew", page)
        self.assertEqual(reader.post(f"/member/loans/{two}/renew", data={"csrf_token": csrf}).status_code, 404)
        self.assertEqual(reader.get("/members").status_code, 401)
        self.assertEqual(reader.post(f"/member/loans/{one}/renew", data={"csrf_token": csrf}).status_code, 302)
        self.assertIn("Renewal pending approval", reader.get("/member").text)
        self.assertIn("Renewal requests", self.client.get("/renewal-requests").text)
        self.assertEqual(self.post("/renewal-requests/1/approve").status_code, 302)
        self.assertEqual(reader.post(f"/member/loans/{one}/renew", data={"csrf_token": csrf}).status_code, 409)
        self.assertIn("Member renewed", self.client.get(f"/loans/{one}").text)

    def test_member_notification_inbox_syncs_and_isolates_read_state(self):
        self.add_book_and_members()
        loan_id = self.post("/borrow", json={"member_id": 1, "book_id": 1}).json["borrow_id"]
        with closing(connect_db(self.database)) as conn, conn:
            conn.execute(
                "UPDATE borrowing SET due_date = date('now', 'localtime', '-2 days') WHERE borrow_id = ?",
                (loan_id,),
            )

        reader, csrf = self.member_client(1)
        inbox = reader.get("/member/inbox")
        self.assertEqual(inbox.status_code, 200)
        self.assertIn("Notification inbox", inbox.text)
        self.assertIn("Loan overdue", inbox.text)
        with closing(connect_db(self.database)) as conn:
            notification = conn.execute(
                "SELECT notification_id FROM member_notifications WHERE member_id = 1 AND kind = 'overdue'"
            ).fetchone()
        self.assertIsNotNone(notification)
        self.assertEqual(
            reader.post(
                f"/member/inbox/{notification['notification_id']}/read",
                data={"csrf_token": csrf},
            ).status_code,
            302,
        )
        self.assertIn("Unread updates</span><strong>0", reader.get("/member/inbox").text)

        second_reader, second_csrf = self.member_client(2)
        self.assertEqual(
            second_reader.post(
                f"/member/inbox/{notification['notification_id']}/read",
                data={"csrf_token": second_csrf},
            ).status_code,
            404,
        )

    def test_member_password_reset_is_one_time_and_revokes_sessions(self):
        self.add_book_and_members()
        self.assertEqual(self.post("/members/1/portal-password", data={"password": "old-member-password"}).status_code, 302)
        visitor = app.test_client()
        page = visitor.get("/member/password-reset")
        csrf = re.search(r'name="csrf_token" value="([^"]+)', page.text)[1]
        response = visitor.post(
            "/member/password-reset",
            data={"csrf_token": csrf, "identity": "one@example.test"},
        )
        self.assertEqual(response.status_code, 200)
        reset_url = re.search(r'href="(http[^\"]+/member/password-reset/[^"]+)"', response.text)[1]
        token = reset_url.rsplit("/", 1)[-1]
        self.assertEqual(visitor.get(reset_url).status_code, 200)
        reset_csrf = re.search(r'name="csrf_token" value="([^"]+)', visitor.get(reset_url).text)[1]
        complete = visitor.post(reset_url, data={
            "csrf_token": reset_csrf,
            "password": "new-member-password",
            "password_confirmation": "new-member-password",
        })
        self.assertEqual(complete.status_code, 200)
        self.assertIn("Your member password has been changed", complete.text)
        replay = app.test_client()
        replay_page = replay.get("/member/password-reset")
        replay_csrf = re.search(r'name="csrf_token" value="([^"]+)', replay_page.text)[1]
        self.assertEqual(replay.post(reset_url, data={"csrf_token": replay_csrf, "password": "another-password", "password_confirmation": "another-password"}).status_code, 410)
        self.assertEqual(visitor.get(f"/member/password-reset/{token}").status_code, 410)

        fresh = app.test_client()
        login_page = fresh.get("/member/sign-in")
        login_csrf = re.search(r'name="csrf_token" value="([^"]+)', login_page.text)[1]
        self.assertEqual(fresh.post("/member/sign-in", data={"csrf_token": login_csrf, "kind": "library", "identity": "1", "password": "old-member-password"}).status_code, 401)
        self.assertEqual(fresh.post("/member/sign-in", data={"csrf_token": login_csrf, "kind": "library", "identity": "1", "password": "new-member-password"}).status_code, 302)

    def test_staff_and_member_can_manage_registered_device_sessions(self):
        staff_sessions = self.client.get("/staff/sessions")
        self.assertEqual(staff_sessions.status_code, 200)
        self.assertIn("This browser", staff_sessions.text)
        with self.client.session_transaction() as browser_session:
            first_hash = session_hash(browser_session["auth_session"])
        second = app.test_client()
        page = second.get("/")
        csrf = re.search(r'name="csrf-token" content="([^"]+)', page.text)[1]
        self.assertEqual(second.post("/loginuser", json={"email": "admin@example.test", "password": "long-demo-password"}, headers={"X-CSRF-Token": csrf}).status_code, 200)
        with second.session_transaction() as browser_session:
            second_hash = session_hash(browser_session["auth_session"])
        self.assertEqual(second.get("/index").status_code, 200)
        self.assertEqual(self.post(f"/staff/sessions/{second_hash}/revoke").status_code, 302)
        self.assertEqual(second.get("/index").status_code, 401)
        self.assertEqual(self.client.get("/index").status_code, 200)
        self.assertNotEqual(first_hash, second_hash)
        self.add_book_and_members()
        reader, _ = self.member_client(1)
        member_sessions = reader.get("/member/sessions")
        self.assertEqual(member_sessions.status_code, 200)
        self.assertIn("This browser", member_sessions.text)

    def test_suspicious_login_alerts_are_scoped_and_acknowledgeable(self):
        second = app.test_client()
        page = second.get("/")
        csrf = re.search(r'name="csrf-token" content="([^"]+)', page.text)[1]
        response = second.post(
            "/loginuser", json={"email": "admin@example.test", "password": "long-demo-password"},
            headers={"X-CSRF-Token": csrf}, environ_base={"REMOTE_ADDR": "203.0.113.10"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        alerts = self.client.get("/staff/login-alerts")
        self.assertEqual(alerts.status_code, 200, alerts.text)
        self.assertIn("New network", alerts.text)
        with closing(connect_db(self.database)) as conn:
            alert = conn.execute(
                "SELECT alert_id, staff_id, acknowledged_at FROM suspicious_login_alerts WHERE principal_type = 'staff'"
            ).fetchone()
            self.assertEqual(alert["staff_id"], 1)
            self.assertIsNone(alert["acknowledged_at"])
        self.assertEqual(self.post(f"/staff/login-alerts/{alert['alert_id']}/acknowledge").status_code, 302)
        with closing(connect_db(self.database)) as conn:
            self.assertIsNotNone(conn.execute(
                "SELECT acknowledged_at FROM suspicious_login_alerts WHERE alert_id = ?", (alert["alert_id"],)
            ).fetchone()[0])

        self.add_book_and_members()
        reader, reader_csrf = self.member_client(1)
        second_member = app.test_client()
        second_sign_in = second_member.get("/member/sign-in")
        second_member_csrf = re.search(r'name="csrf_token" value="([^"]+)', second_sign_in.text)[1]
        self.assertEqual(second_member.post(
            "/member/sign-in",
            data={"csrf_token": second_member_csrf, "kind": "library", "identity": "1", "password": "member-example-password"},
            environ_base={"REMOTE_ADDR": "198.51.100.12"},
        ).status_code, 302)
        member_alerts = reader.get("/member/login-alerts")
        self.assertEqual(member_alerts.status_code, 200, member_alerts.text)
        self.assertIn("New network", member_alerts.text)
        with closing(connect_db(self.database)) as conn:
            member_alert = conn.execute(
                "SELECT alert_id FROM suspicious_login_alerts WHERE principal_type = 'member' AND member_id = 1"
            ).fetchone()
        self.assertEqual(reader.post(
            f"/member/login-alerts/{member_alert['alert_id']}/acknowledge",
            data={"csrf_token": reader_csrf},
        ).status_code, 302)

    def test_api_keys_secure_versioned_read_endpoints_and_can_be_revoked(self):
        self.assertEqual(self.client.get("/staff/api-keys").status_code, 200)
        created = self.post("/staff/api-keys", data={
            "name": "Reporting integration", "expires_days": "90",
            "scopes": ["catalog:read", "stats:read"],
        })
        self.assertEqual(created.status_code, 200, created.text)
        raw_key = re.search(r"lm_live_[A-Za-z0-9_-]+", created.text)[0]
        with closing(connect_db(self.database)) as conn:
            api_key = conn.execute("SELECT api_key_id, key_hash, scopes FROM api_keys").fetchone()
            self.assertNotEqual(api_key["key_hash"], raw_key)
            self.assertEqual(api_key["scopes"], "catalog:read,stats:read")
        self.assertEqual(self.client.get("/api/v1/catalog").status_code, 200)
        self.assertEqual(self.client.get("/api/v1/books").status_code, 401)
        books = self.client.get("/api/v1/books", headers={"Authorization": f"Bearer {raw_key}"})
        self.assertEqual(books.status_code, 200, books.text)
        self.assertEqual(self.client.get("/api/v1/stats", headers={"X-API-Key": raw_key}).status_code, 200)
        self.assertEqual(self.client.get("/api/v1/members", headers={"X-API-Key": raw_key}).status_code, 403)
        openapi = self.client.get("/openapi.json").json
        self.assertEqual(openapi["paths"]["/api/v1/books"]["get"]["security"], [{"ApiKeyBearer": []}])
        self.assertEqual(self.post(f"/staff/api-keys/{api_key['api_key_id']}/revoke").status_code, 302)
        self.assertEqual(self.client.get("/api/v1/books", headers={"X-API-Key": raw_key}).status_code, 401)

    def test_api_rate_limit_dashboard_reports_and_blocks_bursts(self):
        created = self.post("/staff/api-keys", data={
            "name": "Dashboard test", "scopes": "catalog:read", "expires_days": "0",
        })
        raw_key = re.search(r"lm_live_[A-Za-z0-9_-]+", created.text)[0]
        from backend.library_app.security import RateLimitRegistry
        previous = app.extensions["api_rate_limiter"]
        app.extensions["api_rate_limiter"] = RateLimitRegistry(limit=1, window_seconds=60)
        self.addCleanup(app.extensions.__setitem__, "api_rate_limiter", previous)
        headers = {"X-API-Key": raw_key}
        self.assertEqual(self.client.get("/api/v1/books", headers=headers).status_code, 200)
        limited = self.client.get("/api/v1/books", headers=headers)
        self.assertEqual(limited.status_code, 429)
        self.assertIn("Retry-After", limited.headers)
        dashboard = self.client.get("/staff/api-rate-limits")
        self.assertEqual(dashboard.status_code, 200, dashboard.text)
        self.assertIn("api-key:1", dashboard.text)
        self.assertIn("Blocked requests", dashboard.text)
        payload = self.client.get("/staff/api-rate-limits?format=json").json
        self.assertEqual(payload["blocked"], 1)

    def test_staff_can_customize_dashboard_widget_visibility_and_order(self):
        settings = self.client.get("/staff/dashboard-widgets")
        self.assertEqual(settings.status_code, 200, settings.text)
        self.assertIn("Customize dashboard", settings.text)
        saved = self.post("/staff/dashboard-widgets", data={
            "visible": ["attention", "activity"],
            "position_attention": "1", "position_activity": "0",
            "position_summary": "2", "position_quick_actions": "3",
        })
        self.assertEqual(saved.status_code, 302, saved.text)
        dashboard = self.client.get("/index")
        self.assertEqual(dashboard.status_code, 200, dashboard.text)
        self.assertIn("Needs attention", dashboard.text)
        self.assertIn("Recent activity", dashboard.text)
        self.assertNotIn("Your library at a glance", dashboard.text)
        self.assertNotIn("Move work forward", dashboard.text)
        with closing(connect_db(self.database)) as conn:
            rows = conn.execute(
                "SELECT widget_key, position, visible FROM staff_dashboard_widgets WHERE staff_id = 1 ORDER BY position"
            ).fetchall()
        self.assertEqual([(row["widget_key"], row["visible"]) for row in rows], [
            ("activity", 1), ("attention", 1), ("summary", 0), ("quick_actions", 0)
        ])

    def test_data_retention_controls_preview_and_apply_anonymization(self):
        self.add_book_and_members()
        self.assertEqual(self.post("/members/1/archive").status_code, 302)
        with closing(connect_db(self.database)) as conn, conn:
            conn.execute("UPDATE members SET deactivated_at = datetime('now', '-31 days') WHERE member_id = 1")
        saved = self.post("/members/privacy/retention", data={
            "action": "save", "member_inactive_days": "30", "frequency": "manual", "enabled": "on",
        })
        self.assertEqual(saved.status_code, 200, saved.text)
        controls = self.client.get("/members/privacy/retention")
        self.assertEqual(controls.status_code, 200, controls.text)
        self.assertIn("1 record(s) currently match", controls.text)
        preview = self.post("/members/privacy/retention", data={"action": "preview"})
        self.assertEqual(preview.status_code, 200, preview.text)
        with closing(connect_db(self.database)) as conn:
            run = conn.execute("SELECT mode, candidate_count FROM retention_runs ORDER BY run_id DESC LIMIT 1").fetchone()
        self.assertEqual((run["mode"], run["candidate_count"]), ("preview", 1))
        applied = self.post("/members/privacy/retention", data={
            "action": "apply", "confirmation": "APPLY RETENTION",
        })
        self.assertEqual(applied.status_code, 200, applied.text)
        self.assertIn("Retention applied: 1 member(s) anonymized", applied.text)
        with closing(connect_db(self.database)) as conn:
            member = conn.execute("SELECT active, anonymized_at FROM members WHERE member_id = 1").fetchone()
            run = conn.execute("SELECT mode, anonymized_count FROM retention_runs ORDER BY run_id DESC LIMIT 1").fetchone()
        self.assertEqual(member["active"], 0)
        self.assertIsNotNone(member["anonymized_at"])
        self.assertEqual((run["mode"], run["anonymized_count"]), ("apply", 1))

    def test_member_can_save_search_and_favorite_title(self):
        self.add_book_and_members()
        reader, csrf = self.member_client(1)
        catalog = reader.get("/catalog", query_string={"q": "Sample"})
        self.assertEqual(catalog.status_code, 200)
        self.assertIn("Save title", catalog.text)

        saved = reader.post("/member/saved-searches", data={
            "csrf_token": csrf,
            "name": "My sample shelf",
            "q": "Sample",
            "author": "Author",
            "subject": "",
            "availability": "available",
            "sort": "title",
            "branch_id": "",
        })
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(reader.post("/member/favorites/1/toggle", data={"csrf_token": csrf}).status_code, 302)

        page = reader.get("/member/saved-searches")
        self.assertEqual(page.status_code, 200)
        self.assertIn("My sample shelf", page.text)
        self.assertIn("Favorite titles", page.text)
        self.assertIn("Sample", page.text)
        self.assertIn("Saved", reader.get("/catalog", query_string={"q": "Sample"}).text)

        with closing(connect_db(self.database)) as conn:
            saved_search = conn.execute(
                "SELECT saved_search_id FROM member_saved_searches WHERE member_id = 1"
            ).fetchone()
        self.assertIsNotNone(saved_search)
        self.assertEqual(
            reader.post(
                f"/member/saved-searches/{saved_search['saved_search_id']}/delete",
                data={"csrf_token": csrf},
            ).status_code,
            302,
        )
        self.assertEqual(reader.post("/member/favorites/1/toggle", data={"csrf_token": csrf}).status_code, 302)
        self.assertNotIn("My sample shelf", reader.get("/member/saved-searches").text)

    def test_member_dashboard_recommends_unread_titles_by_subject(self):
        self.add_book_and_members()
        with closing(connect_db(self.database)) as conn, conn:
            conn.execute("UPDATE books SET subject = 'Science' WHERE book_id = 1")
        added = self.post("/addbook", data={
            "bookTitle": "Science Companion",
            "bookAuthor": "Another Author",
            "availableCopies": "1",
            "subject": "Science",
        })
        self.assertEqual(added.status_code, 200, added.text)
        self.assertEqual(self.post("/borrow", json={"member_id": 1, "book_id": 1}).status_code, 201)
        reader, _ = self.member_client(1)
        page = reader.get("/member")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Recommended reads", page.text)
        self.assertIn("Science Companion", page.text)

    def test_member_self_checkout_creates_receipt_and_loan(self):
        self.add_book_and_members()
        reader, csrf = self.member_client(1)
        start = reader.get("/member/self-checkout/1")
        self.assertEqual(start.status_code, 200)
        self.assertIn("Confirm self-checkout", start.text)
        completed = reader.post("/member/self-checkout/1", data={
            "csrf_token": csrf,
            "branch_id": "1",
        })
        self.assertEqual(completed.status_code, 200)
        self.assertIn("Checkout complete", completed.text)
        self.assertIn("BOOK-1-001", completed.text)
        with closing(connect_db(self.database)) as conn:
            loan = conn.execute(
                "SELECT member_id, book_id, copy_id FROM borrowing WHERE member_id = 1 AND return_date IS NULL"
            ).fetchone()
            actor = conn.execute("SELECT user_id FROM users WHERE username = 'self-checkout'").fetchone()
            event = conn.execute(
                "SELECT 1 FROM staff_audit WHERE action = 'Checked out' AND staff_id = ?", (actor["user_id"],)
            ).fetchone()
        self.assertEqual((loan["member_id"], loan["book_id"]), (1, 1))
        self.assertIsNotNone(event)

    def test_member_can_edit_own_profile_without_changing_staff_fields(self):
        self.add_book_and_members()
        reader, csrf = self.member_client(1)
        self.assertEqual(reader.get("/member/profile").status_code, 200)
        response = reader.post("/member/profile", data={
            "csrf_token": csrf,
            "name": "Updated Reader",
            "email": "updated@example.test",
            "institution_id": "R-001",
            "class_name": "11",
            "section": "C",
            "department": "Science",
        })
        self.assertEqual(response.status_code, 200)
        with closing(connect_db(self.database)) as conn:
            member = conn.execute("SELECT name, email, member_type, expires_on, class_name FROM members WHERE member_id = 1").fetchone()
        self.assertEqual((member["name"], member["email"], member["class_name"]), ("Updated Reader", "updated@example.test", "11"))
        self.assertEqual((member["member_type"], member["expires_on"]), ("general", None))

    def test_member_can_change_portal_language(self):
        self.add_book_and_members()
        reader, csrf = self.member_client(1)
        self.assertEqual(reader.get("/member/preferences").status_code, 200)
        response = reader.post("/member/preferences", data={"csrf_token": csrf, "locale": "es"})
        self.assertEqual(response.status_code, 302)
        page = reader.get("/member")
        self.assertEqual(page.status_code, 200)
        self.assertIn('<html lang="es">', page.text)
        with closing(connect_db(self.database)) as conn:
            self.assertEqual(conn.execute("SELECT locale FROM members WHERE member_id = 1").fetchone()[0], "es")

    def test_member_email_change_requires_one_time_verification(self):
        self.add_book_and_members()
        reader, csrf = self.member_client(1)
        response = reader.post("/member/profile", data={
            "csrf_token": csrf,
            "name": "One",
            "email": "verified@example.test",
            "institution_id": "",
            "class_name": "",
            "section": "",
            "department": "",
        })
        self.assertEqual(response.status_code, 200)
        token = re.search(r"/member/verify-email/([A-Za-z0-9_-]+)", response.text)[1]
        verify = reader.get(f"/member/verify-email/{token}")
        self.assertEqual(verify.status_code, 200)
        self.assertIn("Email verified", verify.text)
        self.assertEqual(reader.get(f"/member/verify-email/{token}").status_code, 410)
        with closing(connect_db(self.database)) as conn:
            self.assertTrue(conn.execute("SELECT email_verified_at FROM members WHERE member_id = 1").fetchone()[0])

    def test_waitlist_promotes_in_order_and_holds_circulation(self):
        self.add_book_and_members()
        third = self.post("/addmember", data={"name": "Three", "email": "three@example.test"}).json["member_id"]
        first_loan = self.post("/borrow", json={"member_id": 1, "book_id": 1}).json["borrow_id"]
        self.assertEqual(self.post("/borrow", json={"member_id": 1, "book_id": 1}).status_code, 201)
        second_reader, second_token = self.member_client(2)
        third_reader, third_token = self.member_client(third)
        for reader, token in ((second_reader, second_token), (third_reader, third_token)):
            self.assertEqual(reader.post("/member/reserve/1", data={"csrf_token": token}).status_code, 302)
        self.assertIn("Waiting", second_reader.get("/member/reservations").text)
        self.assertIn("Waitlist position: <strong>1</strong>", second_reader.get("/member/reservations").text)
        self.assertIn("Estimated pickup:", second_reader.get("/member/reservations").text)
        self.assertEqual(self.post("/return", json={"borrow_id": first_loan}).status_code, 200)
        self.assertIn("Ready for pickup", second_reader.get("/member/reservations").text)
        inbox = second_reader.get("/member/inbox")
        self.assertIn("Reservation ready for pickup", inbox.text)
        self.assertIn("BOOK-1-001", inbox.text)
        self.assertIn("focus=1", inbox.text)
        self.assertIn("Waiting", third_reader.get("/member/reservations").text)
        self.assertEqual(self.post("/borrow", json={"member_id": third, "accession": "BOOK-1-001"}).status_code, 409)
        with patch("backend.library_app.routes.reservations.send_email") as send:
            self.assertEqual(deliver_ready_holds(self.database, send), (1, 0))
            self.assertEqual(deliver_ready_holds(self.database, send), (0, 0))
            self.assertEqual(send.call_args.args[0], "two@example.test")
            self.assertIn("BOOK-1-001", send.call_args.args[2])
            self.assertIn("service desk", send.call_args.args[2])
        with closing(connect_db(self.database)) as conn, conn:
            conn.execute("UPDATE reservations SET expires_at = '2000-01-01' WHERE status = 'ready'")
        self.assertIn("Ready for pickup", third_reader.get("/member/reservations").text)
        self.assertIn("Expired", second_reader.get("/member/reservations").text)
        self.assertEqual(self.post("/borrow", json={"member_id": third, "accession": "BOOK-1-001"}).status_code, 201)
        self.assertIn("Fulfilled", third_reader.get("/member/reservations").text)

    def test_reservation_calendar_exports_ready_pickup_windows(self):
        self.add_book_and_members()
        first_loan = self.post("/borrow", json={"member_id": 1, "book_id": 1}).json["borrow_id"]
        self.assertEqual(self.post("/borrow", json={"member_id": 1, "book_id": 1}).status_code, 201)
        reader, csrf = self.member_client(2)
        self.assertEqual(reader.post("/member/reserve/1", data={"csrf_token": csrf}).status_code, 302)
        self.assertEqual(self.post("/return", json={"borrow_id": first_loan}).status_code, 200)
        feed = reader.get("/member/reservations/calendar.ics")
        self.assertEqual(feed.status_code, 200)
        self.assertEqual(feed.mimetype, "text/calendar")
        self.assertIn("BEGIN:VCALENDAR", feed.text)
        self.assertIn("BEGIN:VEVENT", feed.text)
        self.assertIn("SUMMARY:Library pickup: Sample", feed.text)
        self.assertIn("LOCATION:Main library", feed.text)
        single = reader.get("/member/reservations/calendar.ics?reservation_id=1")
        self.assertIn("reservation-1@library-management-system", single.text)
        staff_feed = self.client.get("/reservations/calendar.ics")
        self.assertEqual(staff_feed.status_code, 200)
        self.assertIn("BOOK-1-001", feed.text)

    def test_digital_edition_is_visible_and_member_access_is_audited(self):
        self.add_book_and_members()
        saved = self.post("/books/1/digital", data={
            "format": "epub", "resource_url": "/static/ebooks/sample.epub", "active": "on",
        })
        self.assertEqual(saved.status_code, 302)
        self.assertIn("Digital edition", self.client.get("/books/1/copies").text)
        catalog = self.client.get("/catalog")
        self.assertIn("eBook + print", catalog.text)
        self.assertIn("Digital EPUB", catalog.text)
        reader, _ = self.member_client(1)
        opened = reader.get("/member/ebooks/1")
        self.assertEqual(opened.status_code, 302)
        self.assertEqual(opened.location, "/static/ebooks/sample.epub")
        with closing(connect_db(self.database)) as conn:
            event = conn.execute(
                "SELECT digital_id, member_id FROM ebook_access_events ORDER BY event_id DESC LIMIT 1"
            ).fetchone()
        self.assertEqual((event["digital_id"], event["member_id"]), (1, 1))

    def test_policy_documents_are_uploaded_and_available_to_matching_members(self):
        self.add_book_and_members()
        page = self.client.get("/loan-policies")
        self.assertEqual(page.status_code, 200)
        uploaded = self.post("/loan-policies/general/attachments", data={
            "label": "General borrowing policy", "document": (BytesIO(b"library policy"), "borrowing-policy.pdf"),
        }, content_type="multipart/form-data")
        self.assertEqual(uploaded.status_code, 302)
        staff_page = self.client.get("/loan-policies")
        self.assertIn("General borrowing policy", staff_page.text)
        with closing(connect_db(self.database)) as conn:
            document = conn.execute("SELECT document_id FROM policy_documents").fetchone()
        download = self.client.get(f"/loan-policies/attachments/{document['document_id']}")
        self.assertEqual(download.status_code, 200)
        self.assertEqual(download.data, b"library policy")
        download.close()
        reader, _ = self.member_client(1)
        member_page = reader.get("/member/policies")
        self.assertEqual(member_page.status_code, 200)
        self.assertIn("General borrowing policy", member_page.text)
        member_download = reader.get(f"/member/policies/attachments/{document['document_id']}")
        self.assertEqual(member_download.status_code, 200)
        self.assertEqual(member_download.data, b"library policy")
        member_download.close()

    def test_reports_filter_by_date_group_and_keep_excel_cells_literal(self):
        self.add_book_and_members()
        self.post("/borrow", json={"member_id": 1, "accession": "BOOK-1-001"})
        self.post("/borrow", json={"member_id": 2, "accession": "BOOK-1-002"})
        today = date.today()
        yesterday = (today - timedelta(days=1)).isoformat()
        with closing(connect_db(self.database)) as conn, conn:
            conn.execute("UPDATE members SET class_name = '10', department = 'Science' WHERE member_id = 1")
            conn.execute("UPDATE members SET class_name = '11', department = 'Arts' WHERE member_id = 2")
            conn.execute("UPDATE borrowing SET due_date = ?", (yesterday,))
            conn.execute("UPDATE books SET title = '=Literal' WHERE book_id = 1")
        filters = {"kind": "overdue", "start": yesterday, "end": yesterday, "class_name": "10", "department": "science"}
        report = self.client.get("/reports", query_string=filters)
        self.assertIn("BOOK-1-001", report.text)
        self.assertNotIn("BOOK-1-002", report.text)
        self.assertEqual(app.test_client().get("/reports?format=csv").status_code, 401)
        csv_data = self.client.get("/reports", query_string={**filters, "format": "csv"}).data.decode("utf-8-sig")
        self.assertIn("'=Literal", csv_data)
        self.assertNotIn("BOOK-1-002", csv_data)
        response = self.client.get("/reports", query_string={**filters, "format": "xlsx"})
        book = load_workbook(BytesIO(response.data), read_only=True)
        with closing(book):
            cell = book.active["B2"]
            self.assertEqual(cell.value, "=Literal")
            self.assertEqual(cell.data_type, "s")
        stock = self.client.get("/reports", query_string={"kind": "inventory", "start": today.isoformat(), "class_name": "10"})
        self.assertIn("BOOK-1-001", stock.text)
        self.assertNotIn("BOOK-1-002", stock.text)
        circulation = self.client.get("/reports", query_string={"kind": "circulation", "format": "csv", "department": "Arts"})
        self.assertIn(b"BOOK-1-002", circulation.data)
        self.assertNotIn(b"BOOK-1-001", circulation.data)

    def test_stocktake_scans_reconcile_and_restore(self):
        self.add_book_and_members()
        self.post("/copies/1/shelf", data={"shelf": "A"})
        self.post("/copies/2/shelf", data={"shelf": "A"})
        started = self.post("/stocktaking", data={"name": "Summer count", "shelf": "A"})
        self.assertEqual(started.status_code, 302, started.text)
        self.assertEqual(self.post("/stocktaking/1/close").status_code, 409)
        for _ in range(2):
            self.assertEqual(self.post("/stocktaking/1/scan", data={"copy": "LIB-C-1"}).status_code, 302)
        self.assertEqual(self.post("/stocktaking/1/copies/2", data={"outcome": "damaged", "reason": "Missing pages"}).status_code, 302)
        self.assertIn("Damaged", self.client.get("/books/1/copies").text)
        self.assertEqual(self.client.get("/books").json[0]["availableCopies"], 1)
        self.assertEqual(self.post("/stocktaking/1/close").status_code, 302)
        self.assertEqual(self.post("/stocktaking/1/scan", data={"copy": "LIB-C-1"}).status_code, 409)
        self.assertEqual(self.post("/copies/2/restore", data={"reason": "Repaired"}).status_code, 302)
        self.assertEqual(self.client.get("/books").json[0]["availableCopies"], 2)

    def test_payments_are_idempotent_waive_remainders_and_disable_new_fines(self):
        self.add_book_and_members()
        loan = self.post("/borrow", json={"member_id": 1, "book_id": 1}).json["borrow_id"]
        with closing(connect_db(self.database)) as conn, conn:
            conn.execute("UPDATE borrowing SET due_date = ?, daily_fee_cents = 250 WHERE borrow_id = ?",
                         ((date.today() - timedelta(days=2)).isoformat(), loan))
        self.assertEqual(self.post("/return", json={"borrow_id": loan}).json["late_fee"], 5)
        form = {"amount": "1.25", "method": "cash", "submission": "A" * 32}
        paid = self.post(f"/loans/{loan}/payments", data=form)
        self.assertEqual(paid.status_code, 302, paid.text)
        self.assertEqual(self.post(f"/loans/{loan}/payments", data=form).location, paid.location)
        self.assertEqual(self.post(f"/loans/{loan}/payments", data={**form, "amount": "4.00", "submission": "B" * 32}).status_code, 409)
        self.assertIn("1.25", self.client.get(paid.location).text)
        self.assertEqual(self.post(f"/loans/{loan}/waive-fine", data={"reason": "Approved remainder"}).status_code, 302)
        balance = self.client.get("/feehistory").json[0]
        self.assertEqual((balance["paid_cents"], balance["waived_cents"], balance["balance_cents"]), (125, 375, 0))
        reader, _ = self.member_client(2)
        self.assertEqual(reader.get("/member/payments/1").status_code, 404)
        second = self.post("/borrow", json={"member_id": 2, "book_id": 1}).json["borrow_id"]
        with closing(connect_db(self.database)) as conn, conn:
            conn.execute("UPDATE borrowing SET due_date = ?, daily_fee_cents = 100 WHERE borrow_id = ?",
                         ((date.today() - timedelta(days=1)).isoformat(), second))
        self.assertEqual(self.post("/fines/settings", data={"enabled": "0"}).status_code, 302)
        self.assertEqual(self.post("/return", json={"borrow_id": second}).json["late_fee"], 0)

    def test_acquisition_partial_receipts_update_catalog_atomically(self):
        self.assertEqual(self.post("/acquisitions/sources", data={"kind": "purchase", "name": "Supplier"}).status_code, 302)
        request = self.post("/acquisitions", data={
            "source_id": "1", "title": "Algebra", "author": "Writer", "quantity": "3", "estimated_cost": "12.50",
        })
        self.assertEqual(request.status_code, 302, request.text)
        self.assertEqual(self.post("/acquisitions/1/receive", data={"accessions": "A-1", "unit_cost": "12.00"}).status_code, 302)
        conflict = self.post("/acquisitions/1/receive", data={"accessions": "A-2\nA-1", "unit_cost": "10.00"})
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(self.client.get("/books").json[0]["availableCopies"], 1)
        self.assertEqual(self.post("/acquisitions/1/receive", data={"accessions": "A-2\nA-3", "unit_cost": "10.00"}).status_code, 302)
        self.assertEqual(self.client.get("/books").json[0]["availableCopies"], 3)
        self.assertIn("32.00", self.client.get("/acquisitions/1").text)
        self.assertEqual(self.post("/acquisitions/1/receive", data={"accessions": "A-4"}).status_code, 409)

    def test_semester_bulk_issue_return_and_clearance(self):
        self.add_book_and_members()
        today = date.today()
        end = (today + timedelta(days=30)).isoformat()
        with closing(connect_db(self.database)) as conn, conn:
            conn.execute("UPDATE members SET member_type = 'student', class_name = '10', section = 'B'")
        created = self.post("/semesters", data={"name": "Term 1", "starts_on": today.isoformat(), "ends_on": end})
        self.assertEqual(created.status_code, 302, created.text)
        fields = {"class_name": "10", "section": "B", "book_id": "1"}
        self.assertEqual(self.post("/semesters/1/issue", data=fields).status_code, 302)
        self.assertEqual(self.post("/semesters/1/issue", data=fields).status_code, 302)
        loans = self.client.get("/borrow-history").json
        self.assertEqual(len(loans), 2)
        self.assertTrue(all(loan["due_date"] == end and loan["renewal_limit"] == 0 for loan in loans))
        self.assertIn("Pending", self.client.get("/semesters/1/clearance").text)
        self.assertEqual(self.post("/semesters/1/collect", data={"copies": "LIB-C-1\nWRONG"}).status_code, 409)
        self.assertEqual(len(self.client.get("/borrow-history").json), 2)
        self.assertEqual(self.post("/semesters/1/collect", data={"copies": "LIB-C-1\nBOOK-1-002"}).status_code, 302)
        self.assertEqual(self.client.get("/semesters/1/clearance?format=csv").data.count(b"Cleared"), 2)

    def test_roster_preview_upserts_staff_and_students_atomically(self):
        def upload(content, mode):
            return self.post("/institution", data={"mode": mode, "roster": (BytesIO(content), "roster.csv")})
        base = b"institution_id,name,member_type,class_name,active\n001,Student,student,10,1\nS02,Teacher,staff,,1\n"
        self.assertIn("Preview", upload(base, "preview").text)
        self.assertEqual(self.client.get("/members").json, [])
        self.assertEqual(upload(base, "apply").status_code, 200)
        self.assertEqual(upload(base.replace(b"Student,student,10", b"Student,student,11"), "apply").status_code, 200)
        roster = {m["institution_id"]: m for m in self.client.get("/members").json}
        self.assertEqual(roster["001"]["class_name"], "11")
        self.assertEqual(roster["S02"]["member_type"], "staff")
        self.assertEqual(upload(base + b"S02,Duplicate,staff,,1\n", "apply").status_code, 400)
        self.assertEqual(len(self.client.get("/members").json), 2)
        self.assertIn("11", next(m["class_name"] for m in self.client.get("/members").json if m["institution_id"] == "001"))

    @unittest.skipUnless(find_spec("authlib"), "Authlib not installed")
    def test_oidc_validates_tokens_and_uses_explicit_account_links(self):
        from joserfc import jwk, jwt
        from requests import Response
        from backend.library_app.routes.integration import configure_oidc

        issuer = "https://school.example.test"
        key = jwk.RSAKey.generate_key(parameters={"kid": "demo"})
        claims = {"iss": issuer, "sub": "staff-subject", "aud": "library-client"}
        bad_nonce = False
        metadata = {
            "issuer": issuer,
            "authorization_endpoint": issuer + "/authorize",
            "token_endpoint": issuer + "/token",
            "jwks_uri": issuer + "/jwks",
            "id_token_signing_alg_values_supported": ["RS256"],
        }

        def provider(method, url, **kwargs):
            if url.endswith("openid-configuration"):
                payload = metadata
            elif url.endswith("/jwks"):
                payload = {"keys": [key.as_dict(private=False)]}
            else:
                self.assertEqual(url, issuer + "/token")
                self.assertIn("code_verifier", kwargs["data"])
                token = jwt.encode({"alg": "RS256", "kid": "demo"},
                                   {**claims, "nonce": "incorrect" if bad_nonce else claims["nonce"],
                                    "iat": int(time.time()), "exp": int(time.time()) + 60}, key)
                payload = {"access_token": "dummy", "token_type": "Bearer", "id_token": token}
            response = Response()
            response.status_code = 200
            response._content = json.dumps(payload).encode()
            return response

        with patch.dict(app.config), patch.dict(app.extensions), patch("requests.sessions.Session.request", side_effect=provider):
            configure_oidc(app, {"ISSUER": issuer, "CLIENT_ID": "library-client", "CLIENT_SECRET": "mock-secret",
                                 "CALLBACK": "https://library.example.test/institution/callback"})
            self.assertEqual(self.post("/institution/identities", data={"account": 1, "kind": "staff", "subject": "staff-subject"}).status_code, 302)

            def sign_in(client):
                flow = client.get("/institution/sign-in")
                self.assertEqual(flow.status_code, 302, flow.text)
                query = parse_qs(urlsplit(flow.location).query)
                self.assertEqual(query["code_challenge_method"], ["S256"])
                claims["nonce"] = query["nonce"][0]
                return client.get("/institution/callback", query_string={"code": "demo", "state": query["state"][0]})

            client = app.test_client()
            self.assertEqual(sign_in(client).location, "/index")
            self.assertEqual(client.get("/staff").status_code, 200)
            self.assertEqual(self.post("/institution/identities/1/unlink").status_code, 302)
            self.assertEqual(client.get("/staff").status_code, 401)
            self.assertEqual(sign_in(app.test_client()).status_code, 403)
            bad_nonce = True
            self.assertEqual(sign_in(app.test_client()).status_code, 401)

    def test_branch_transfer_excludes_transit_and_preserves_checkout_reporting(self):
        self.add_book_and_members()
        self.assertEqual(self.post("/branches", data={"code": "NORTH", "name": "North library", "campus": "North campus"}).status_code, 302)
        moved = self.post("/copies/1/transfer", data={"to_branch_id": 2, "destination_shelf": "N-2", "reason": "Course demand"})
        self.assertEqual(moved.status_code, 302, moved.text)
        self.assertEqual(self.client.get("/books").json[0]["availableCopies"], 1)
        self.assertEqual(self.post("/borrow", json={"member_id": 1, "copy_label": "LIB-C-1"}).status_code, 409)
        self.assertIn("In transit", self.client.get("/books/1/copies").text)
        self.assertEqual(self.post("/transfers/1/received").status_code, 302)
        self.assertEqual(self.post("/transfers/1/received").status_code, 409)
        catalog = self.client.get("/catalog?branch_id=2").text
        self.assertIn("North library", catalog)
        self.assertIn("N-2", catalog)
        self.assertNotIn("BOOK-1-002", self.client.get("/reports?kind=inventory&branch_id=2").text)
        reader, csrf = self.member_client(1)
        self.assertEqual(reader.post("/member/reserve/1", data={"csrf_token": csrf, "branch_id": "2"}).status_code, 302)
        self.assertIn("North library", reader.get("/member/reservations").text)
        self.assertEqual(self.post("/borrow", json={"member_id": 2, "accession": "BOOK-1-001"}).status_code, 409)
        self.assertEqual(self.post("/borrow", json={"member_id": 2, "accession": "BOOK-1-002"}).status_code, 201)
        self.assertEqual(self.post("/borrow", json={"member_id": 1, "accession": "BOOK-1-001"}).status_code, 201)
        circulation = self.client.get("/reports?kind=circulation&branch_id=2&format=csv").data
        self.assertIn(b"BOOK-1-001", circulation)
        self.assertIn(b"North library", circulation)
        self.assertNotIn(b"BOOK-1-002", circulation)

    def test_background_export_job_completes(self):
        response = self.post("/reports/export", data={
            "kind": "overdue", "format": "csv", "start": "", "end": "",
            "class_name": "", "department": "", "branch_id": "",
        })
        self.assertEqual(response.status_code, 302, response.text)
        with closing(connect_db(self.database)) as conn:
            job = conn.execute("SELECT job_id, status FROM export_jobs").fetchone()
        self.assertEqual(job["status"], "queued")

        from backend.library_app.workers.exports import run_export_jobs
        output = self.database.parent / "exports"
        files = run_export_jobs(self.database, output)

        self.assertEqual(len(files), 1)
        with closing(connect_db(self.database)) as conn:
            job = conn.execute("SELECT status, file_path FROM export_jobs WHERE job_id = ?", (job["job_id"],)).fetchone()
        self.assertEqual(job["status"], "completed")
        self.assertTrue(Path(job["file_path"]).exists())
        self.assertIn("Loan ID", Path(job["file_path"]).read_text(encoding="utf-8-sig"))

    def test_bulk_catalog_and_member_actions_are_audited(self):
        self.add_book_and_members()

        page = self.client.get("/staff/bulk-actions")
        self.assertEqual(page.status_code, 200, page.text)
        self.assertIn("Bulk actions", page.text)
        self.assertIn("Catalog actions", page.text)
        self.assertIn("Member actions", page.text)

        catalog = self.post(
            "/staff/bulk-actions/catalog",
            data={
                "book_ids": ["1"],
                "action": "set_subject",
                "subject": "Computer science",
                "reason": "Align course taxonomy",
            },
        )
        self.assertEqual(catalog.status_code, 302, catalog.text)

        members = self.post(
            "/staff/bulk-actions/members",
            data={
                "member_ids": ["1", "2"],
                "action": "set_type",
                "member_type": "student",
                "reason": "Apply student enrollment batch",
            },
        )
        self.assertEqual(members.status_code, 302, members.text)

        with closing(connect_db(self.database)) as conn:
            self.assertEqual(conn.execute("SELECT subject FROM books WHERE book_id = 1").fetchone()[0], "Computer science")
            self.assertEqual(
                [row[0] for row in conn.execute("SELECT member_type FROM members ORDER BY member_id")],
                ["student", "student"],
            )
            audits = conn.execute(
                "SELECT COUNT(*) FROM staff_audit WHERE action IN ('Bulk catalog action', 'Bulk member action')"
            ).fetchone()[0]
        self.assertEqual(audits, 3)

    def test_bulk_withdraw_skips_titles_in_active_circulation(self):
        self.add_book_and_members()
        self.assertEqual(
            self.post("/borrow", json={"member_id": 1, "accession": "BOOK-1-001"}).status_code,
            201,
        )
        response = self.post(
            "/staff/bulk-actions/catalog",
            data={
                "book_ids": ["1"],
                "action": "withdraw",
                "reason": "Retire damaged title",
            },
        )
        self.assertEqual(response.status_code, 302, response.text)
        with closing(connect_db(self.database)) as conn:
            statuses = [row[0] for row in conn.execute("SELECT status FROM book_copies WHERE book_id = 1 ORDER BY copy_id")]
        self.assertEqual(statuses, ["loaned", "available"])

    def test_bulk_member_actions_are_admin_only(self):
        self.add_book_and_members()
        with closing(connect_db(self.database)) as conn, conn:
            conn.execute("UPDATE users SET role = 'librarian' WHERE user_id = 1")
        response = self.post(
            "/staff/bulk-actions/members",
            data={"member_ids": ["1"], "action": "deactivate", "reason": "Account review"},
        )
        self.assertEqual(response.status_code, 403)
