import os
import sqlite3
from contextlib import closing
from pathlib import Path

from .database_backends import connect_postgresql, is_postgresql_database

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATABASE = PROJECT_ROOT / "instance" / "library.db"


def connect_db(path=None):
    database = path or os.environ.get("LIBRARY_DATABASE") or DEFAULT_DATABASE
    if is_postgresql_database(database):
        return connect_postgresql(database)
    conn = sqlite3.connect(database)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def add_staff_roles(conn):
    conn.execute("ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'librarian' CHECK (role IN ('admin', 'librarian'))")
    conn.execute("ALTER TABLE users ADD COLUMN active INTEGER NOT NULL DEFAULT 0")
    conn.execute("ALTER TABLE users ADD COLUMN session_version INTEGER NOT NULL DEFAULT 0")


def add_book_copies(conn):
    conn.execute("""
        CREATE TABLE book_copies (
            copy_id INTEGER PRIMARY KEY,
            book_id INTEGER NOT NULL REFERENCES books(book_id),
            accession TEXT NOT NULL UNIQUE COLLATE NOCASE,
            shelf TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'available'
                CHECK (status IN ('available', 'loaned', 'withdrawn'))
        )
    """)
    conn.execute("CREATE INDEX book_copy_inventory ON book_copies(book_id, status)")
    conn.execute("ALTER TABLE borrowing ADD COLUMN copy_id INTEGER REFERENCES book_copies(copy_id)")
    conn.execute("""
        CREATE UNIQUE INDEX one_live_loan_per_copy ON borrowing(copy_id)
        WHERE return_date IS NULL AND copy_id IS NOT NULL
    """)
    for book in conn.execute("SELECT book_id, CAST(available_copies AS INTEGER) AS copies FROM books").fetchall():
        book_id = book["book_id"]
        loans = conn.execute(
            "SELECT borrow_id FROM borrowing WHERE book_id = ? AND return_date IS NULL ORDER BY borrow_id",
            (book_id,),
        ).fetchall()
        for index in range(max(book["copies"], len(loans))):
            accession = f"BOOK-{book_id}-{index + 1:03d}"
            status = "loaned" if index < len(loans) else "available"
            copy = conn.execute(
                "INSERT INTO book_copies (book_id, accession, status) VALUES (?, ?, ?)",
                (book_id, accession, status),
            )
            if index < len(loans):
                conn.execute(
                    "UPDATE borrowing SET copy_id = ? WHERE borrow_id = ?",
                    (copy.lastrowid, loans[index]["borrow_id"]),
                )


def add_circulation_history(conn):
    conn.execute("ALTER TABLE borrowing ADD COLUMN voided_at TEXT")
    conn.execute("DROP INDEX one_live_loan_per_copy")
    conn.execute("""
        CREATE UNIQUE INDEX one_live_loan_per_copy ON borrowing(copy_id)
        WHERE return_date IS NULL AND voided_at IS NULL AND copy_id IS NOT NULL
    """)
    conn.execute("""
        CREATE TABLE loan_events (
            event_id INTEGER PRIMARY KEY,
            borrow_id INTEGER NOT NULL REFERENCES borrowing(borrow_id),
            staff_id INTEGER NOT NULL REFERENCES users(user_id),
            action TEXT NOT NULL,
            event_date TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            note TEXT NOT NULL DEFAULT ''
        )
    """)
    conn.execute("CREATE INDEX events_by_loan ON loan_events(borrow_id, event_id)")


def add_loan_policies(conn):
    conn.execute("""
        CREATE TABLE loan_policies (
            member_type TEXT PRIMARY KEY,
            loan_days INTEGER NOT NULL CHECK (loan_days BETWEEN 1 AND 365),
            loan_limit INTEGER NOT NULL CHECK (loan_limit BETWEEN 1 AND 100),
            renewal_limit INTEGER NOT NULL CHECK (renewal_limit BETWEEN 0 AND 20),
            daily_fee_cents INTEGER NOT NULL CHECK (daily_fee_cents BETWEEN 0 AND 100000)
        )
    """)
    conn.executemany(
        "INSERT INTO loan_policies VALUES (?, 14, 5, 1, 0)",
        ((member_type,) for member_type in ("general", "student", "staff")),
    )
    conn.execute(
        "ALTER TABLE members ADD COLUMN member_type TEXT NOT NULL DEFAULT 'general' "
        "CHECK (member_type IN ('general', 'student', 'staff'))"
    )
    conn.execute("ALTER TABLE borrowing ADD COLUMN due_date TEXT")
    conn.execute("ALTER TABLE borrowing ADD COLUMN loan_days INTEGER NOT NULL DEFAULT 14")
    conn.execute("ALTER TABLE borrowing ADD COLUMN renewal_limit INTEGER NOT NULL DEFAULT 1")
    conn.execute("ALTER TABLE borrowing ADD COLUMN renewals INTEGER NOT NULL DEFAULT 0")
    conn.execute("ALTER TABLE borrowing ADD COLUMN daily_fee_cents INTEGER NOT NULL DEFAULT 0")
    conn.execute("""
        UPDATE borrowing SET due_date = date(borrow_date, '+14 days')
        WHERE return_date IS NULL AND voided_at IS NULL
    """)
    conn.execute("""
        CREATE INDEX open_loans_by_member ON borrowing(member_id)
        WHERE return_date IS NULL AND voided_at IS NULL
    """)


def add_import_batches(conn):
    conn.execute("""
        CREATE TABLE import_batches (
            token TEXT PRIMARY KEY,
            staff_id INTEGER NOT NULL REFERENCES users(user_id),
            kind TEXT NOT NULL,
            payload TEXT NOT NULL,
            expires_at TEXT NOT NULL
        )
    """)
    conn.execute("CREATE INDEX import_expiration ON import_batches(expires_at)")


def add_member_profiles(conn):
    conn.execute("ALTER TABLE members ADD COLUMN institution_id TEXT COLLATE NOCASE")
    conn.execute("ALTER TABLE members ADD COLUMN class_name TEXT NOT NULL DEFAULT ''")
    conn.execute("ALTER TABLE members ADD COLUMN section TEXT NOT NULL DEFAULT ''")
    conn.execute("ALTER TABLE members ADD COLUMN department TEXT NOT NULL DEFAULT ''")
    conn.execute("ALTER TABLE members ADD COLUMN expires_on TEXT")
    conn.execute("ALTER TABLE members ADD COLUMN active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))")
    conn.execute("CREATE UNIQUE INDEX unique_institution_id ON members(institution_id)")


def add_reminders(conn):
    conn.execute("""
        CREATE TABLE reminder_settings (
            settings_id INTEGER PRIMARY KEY CHECK (settings_id = 1),
            due_lead_days INTEGER NOT NULL CHECK (due_lead_days BETWEEN -1 AND 30),
            overdue_repeat_days INTEGER NOT NULL CHECK (overdue_repeat_days BETWEEN 0 AND 30)
        )
    """)
    conn.execute("INSERT INTO reminder_settings VALUES (1, -1, 0)")
    conn.execute("""
        CREATE TABLE reminder_deliveries (
            notice_key TEXT PRIMARY KEY,
            borrow_id INTEGER NOT NULL REFERENCES borrowing(borrow_id),
            kind TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('sending', 'sent', 'failed')),
            attempts INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)


def add_staff_audit(conn):
    conn.execute("ALTER TABLE book_copies ADD COLUMN lost_at TEXT")
    conn.execute("""
        CREATE TABLE fine_waivers (
            borrow_id INTEGER PRIMARY KEY REFERENCES latefee(borrow_id),
            staff_id INTEGER NOT NULL REFERENCES users(user_id),
            reason TEXT NOT NULL,
            waived_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE TABLE staff_audit (
            audit_id INTEGER PRIMARY KEY,
            staff_id INTEGER NOT NULL REFERENCES users(user_id),
            action TEXT NOT NULL,
            record_kind TEXT NOT NULL,
            record_id INTEGER NOT NULL,
            reason TEXT NOT NULL,
            event_date TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        INSERT INTO staff_audit (staff_id, action, record_kind, record_id, reason, event_date)
        SELECT staff_id, action, 'loan', borrow_id, COALESCE(NULLIF(note, ''), action), event_date
        FROM loan_events ORDER BY event_id
    """)


def add_catalog_metadata(conn):
    conn.execute("ALTER TABLE books ADD COLUMN isbn TEXT NOT NULL DEFAULT ''")
    conn.execute("ALTER TABLE books ADD COLUMN subject TEXT NOT NULL DEFAULT ''")


def add_member_portal(conn):
    conn.execute("""
        CREATE TABLE member_credentials (
            member_id INTEGER PRIMARY KEY REFERENCES members(member_id),
            password_hash TEXT NOT NULL,
            session_version INTEGER NOT NULL DEFAULT 0
        )
    """)
    conn.execute("""
        CREATE TABLE member_renewals (
            renewal_id INTEGER PRIMARY KEY,
            borrow_id INTEGER NOT NULL REFERENCES borrowing(borrow_id),
            renewed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            old_due_date TEXT NOT NULL,
            new_due_date TEXT NOT NULL
        )
    """)


def add_reservations(conn):
    conn.execute("""
        CREATE TABLE reservations (
            reservation_id INTEGER PRIMARY KEY,
            book_id INTEGER NOT NULL REFERENCES books(book_id),
            member_id INTEGER NOT NULL REFERENCES members(member_id),
            copy_id INTEGER REFERENCES book_copies(copy_id),
            status TEXT NOT NULL DEFAULT 'waiting'
                CHECK (status IN ('waiting', 'ready', 'fulfilled', 'expired', 'cancelled')),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            expires_at TEXT,
            ready_cycle INTEGER NOT NULL DEFAULT 0,
            notice_status TEXT NOT NULL DEFAULT 'pending'
                CHECK (notice_status IN ('pending', 'sending', 'sent', 'failed')),
            notice_attempts INTEGER NOT NULL DEFAULT 0,
            notice_at TEXT
        )
    """)
    conn.execute("""
        CREATE UNIQUE INDEX one_live_reservation_per_title ON reservations(book_id, member_id)
        WHERE status IN ('waiting', 'ready')
    """)
    conn.execute("""
        CREATE UNIQUE INDEX one_ready_hold_per_copy ON reservations(copy_id) WHERE status = 'ready'
    """)
    conn.execute("CREATE INDEX reservation_queue ON reservations(book_id, status, reservation_id)")


def add_report_inventory_dates(conn):
    conn.execute("ALTER TABLE book_copies ADD COLUMN added_on TEXT")
    if getattr(conn, "backend", "sqlite") == "postgres":
        return
    conn.execute("""
        CREATE TRIGGER set_copy_added_date AFTER INSERT ON book_copies
        WHEN NEW.added_on IS NULL
        BEGIN
            UPDATE book_copies SET added_on = date('now', 'localtime') WHERE copy_id = NEW.copy_id;
        END
    """)


def add_stocktaking(conn):
    conn.execute("ALTER TABLE book_copies ADD COLUMN damaged_at TEXT")
    conn.execute("""
        CREATE TABLE stocktakes (
            stocktake_id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            shelf TEXT NOT NULL,
            opened_by INTEGER NOT NULL REFERENCES users(user_id),
            opened_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            closed_at TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE stocktake_items (
            stocktake_id INTEGER NOT NULL REFERENCES stocktakes(stocktake_id),
            copy_id INTEGER NOT NULL REFERENCES book_copies(copy_id),
            expected_shelf TEXT NOT NULL,
            outcome TEXT NOT NULL DEFAULT 'pending'
                CHECK (outcome IN ('pending', 'seen', 'lost', 'damaged', 'withdrawn', 'reviewed')),
            recorded_by INTEGER REFERENCES users(user_id),
            reason TEXT,
            recorded_at TEXT,
            PRIMARY KEY (stocktake_id, copy_id)
        )
    """)


def add_fine_payments(conn):
    conn.execute("ALTER TABLE latefee ADD COLUMN charge_cents INTEGER")
    conn.execute("UPDATE latefee SET charge_cents = CAST(ROUND(fees * 100) AS INTEGER)")
    conn.execute("ALTER TABLE fine_waivers ADD COLUMN waived_cents INTEGER")
    greatest = "GREATEST" if getattr(conn, "backend", "sqlite") == "postgres" else "MAX"
    conn.execute("""
        UPDATE fine_waivers SET waived_cents = (
            SELECT charge_cents FROM latefee WHERE latefee.borrow_id = fine_waivers.borrow_id
        )
    """)
    conn.execute("""
        CREATE TABLE fine_payments (
            payment_id INTEGER PRIMARY KEY,
            borrow_id INTEGER NOT NULL REFERENCES latefee(borrow_id),
            staff_id INTEGER NOT NULL REFERENCES users(user_id),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            method TEXT NOT NULL CHECK (method IN ('cash', 'card', 'bank', 'other')),
            reference TEXT NOT NULL DEFAULT '',
            submission TEXT NOT NULL UNIQUE,
            paid_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX fine_payments_by_loan ON fine_payments(borrow_id)")
    conn.execute("""
        CREATE TABLE finance_settings (
            settings_id INTEGER PRIMARY KEY CHECK (settings_id = 1),
            fines_enabled INTEGER NOT NULL CHECK (fines_enabled IN (0, 1))
        )
    """)
    conn.execute("INSERT INTO finance_settings VALUES (1, 1)")
    conn.execute(f"""
        CREATE VIEW fine_balances AS
        SELECT f.borrow_id, f.date, COALESCE(f.charge_cents, CAST(ROUND(f.fees * 100) AS INTEGER)) AS charge_cents,
               COALESCE(p.paid_cents, 0) AS paid_cents, COALESCE(w.waived_cents, 0) AS waived_cents,
               w.waived_at, w.reason, {greatest}(0,
                   COALESCE(f.charge_cents, CAST(ROUND(f.fees * 100) AS INTEGER))
                   - COALESCE(p.paid_cents, 0) - COALESCE(w.waived_cents, 0)
               ) AS balance_cents
        FROM latefee f LEFT JOIN (
            SELECT borrow_id, SUM(amount_cents) AS paid_cents FROM fine_payments GROUP BY borrow_id
        ) p USING (borrow_id) LEFT JOIN fine_waivers w USING (borrow_id)
    """)


def add_acquisitions(conn):
    conn.execute("""
        CREATE TABLE acquisition_sources (
            source_id INTEGER PRIMARY KEY,
            kind TEXT NOT NULL CHECK (kind IN ('purchase', 'donation')),
            name TEXT NOT NULL COLLATE NOCASE,
            contact TEXT NOT NULL DEFAULT '',
            UNIQUE (kind, name)
        )
    """)
    conn.execute("""
        CREATE TABLE acquisitions (
            acquisition_id INTEGER PRIMARY KEY,
            source_id INTEGER NOT NULL REFERENCES acquisition_sources(source_id),
            book_id INTEGER REFERENCES books(book_id),
            title TEXT NOT NULL, author TEXT NOT NULL, isbn TEXT NOT NULL, subject TEXT NOT NULL,
            requested_qty INTEGER NOT NULL CHECK (requested_qty BETWEEN 1 AND 500),
            estimated_unit_cents INTEGER NOT NULL CHECK (estimated_unit_cents >= 0),
            note TEXT NOT NULL, requested_by INTEGER NOT NULL REFERENCES users(user_id),
            requested_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            cancelled_at TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE acquisition_receipts (
            receipt_id INTEGER PRIMARY KEY,
            acquisition_id INTEGER NOT NULL REFERENCES acquisitions(acquisition_id),
            quantity INTEGER NOT NULL CHECK (quantity > 0),
            unit_cents INTEGER NOT NULL CHECK (unit_cents >= 0),
            received_by INTEGER NOT NULL REFERENCES users(user_id),
            received_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("ALTER TABLE book_copies ADD COLUMN acquisition_receipt_id INTEGER REFERENCES acquisition_receipts(receipt_id)")


def add_semesters(conn):
    conn.execute("""
        CREATE TABLE semesters (
            semester_id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE COLLATE NOCASE,
            starts_on TEXT NOT NULL,
            ends_on TEXT NOT NULL CHECK (ends_on >= starts_on)
        )
    """)
    conn.execute("ALTER TABLE borrowing ADD COLUMN semester_id INTEGER REFERENCES semesters(semester_id)")
    conn.execute("""
        CREATE UNIQUE INDEX one_textbook_per_member_semester ON borrowing(semester_id, member_id, book_id)
        WHERE semester_id IS NOT NULL AND voided_at IS NULL
    """)
    conn.execute("""
        CREATE TABLE semester_roster (
            semester_id INTEGER NOT NULL REFERENCES semesters(semester_id),
            member_id INTEGER NOT NULL REFERENCES members(member_id),
            class_name TEXT NOT NULL,
            section TEXT NOT NULL,
            PRIMARY KEY (semester_id, member_id)
        )
    """)


def add_institutional_identities(conn):
    conn.execute("""
        CREATE TABLE institutional_identities (
            identity_id INTEGER PRIMARY KEY AUTOINCREMENT,
            issuer TEXT NOT NULL,
            subject TEXT NOT NULL,
            staff_id INTEGER REFERENCES users(user_id),
            member_id INTEGER REFERENCES members(member_id),
            session_version INTEGER NOT NULL DEFAULT 0,
            CHECK ((staff_id IS NULL) <> (member_id IS NULL)),
            UNIQUE (issuer, subject),
            UNIQUE (issuer, staff_id),
            UNIQUE (issuer, member_id)
        )
    """)


def add_branches(conn):
    conn.execute("""
        CREATE TABLE branches (
            branch_id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            campus TEXT NOT NULL DEFAULT ''
        )
    """)
    conn.execute("INSERT INTO branches VALUES (1, 'MAIN', 'Main library', '')")
    for table, column in (("book_copies", "branch_id"), ("borrowing", "checkout_branch_id"),
                          ("reservations", "branch_id"), ("stocktakes", "branch_id")):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} INTEGER REFERENCES branches(branch_id)")
        conn.execute(f"UPDATE {table} SET {column} = 1")
    conn.execute("""
        CREATE TABLE copy_transfers (
            transfer_id INTEGER PRIMARY KEY,
            copy_id INTEGER NOT NULL REFERENCES book_copies(copy_id),
            from_branch_id INTEGER NOT NULL REFERENCES branches(branch_id),
            to_branch_id INTEGER NOT NULL REFERENCES branches(branch_id),
            destination_shelf TEXT NOT NULL,
            reason TEXT NOT NULL,
            opened_by INTEGER NOT NULL REFERENCES users(user_id),
            opened_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            state TEXT NOT NULL DEFAULT 'in_transit' CHECK (state IN ('in_transit', 'received', 'cancelled')),
            closed_by INTEGER REFERENCES users(user_id),
            closed_at TEXT,
            CHECK (from_branch_id <> to_branch_id)
        )
    """)
    conn.execute("CREATE UNIQUE INDEX one_open_copy_transfer ON copy_transfers(copy_id) WHERE state = 'in_transit'")
    conn.execute("CREATE INDEX copies_by_branch_status ON book_copies(branch_id, status, book_id)")
    conn.execute("CREATE INDEX loans_by_branch ON borrowing(checkout_branch_id, borrow_date)")


def add_login_security(conn):
    """Track failed sign-ins and the last successful authentication."""
    conn.execute("ALTER TABLE users ADD COLUMN failed_login_count INTEGER NOT NULL DEFAULT 0")
    conn.execute("ALTER TABLE users ADD COLUMN locked_until TEXT")
    conn.execute("ALTER TABLE users ADD COLUMN last_login_at TEXT")


def add_staff_mfa(conn):
    conn.execute("ALTER TABLE users ADD COLUMN mfa_secret TEXT")
    conn.execute("ALTER TABLE users ADD COLUMN mfa_enabled INTEGER NOT NULL DEFAULT 0 CHECK (mfa_enabled IN (0, 1))")


def add_staff_permissions(conn):
    conn.execute("""
        CREATE TABLE staff_permissions (
            staff_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
            permission TEXT NOT NULL CHECK (permission IN ('circulation', 'inventory', 'finance', 'reports')),
            granted INTEGER NOT NULL DEFAULT 1 CHECK (granted IN (0, 1)),
            PRIMARY KEY (staff_id, permission)
        )
    """)


def add_staff_account_tokens(conn):
    conn.execute("""
        CREATE TABLE staff_invitations (
            token_hash TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            email TEXT NOT NULL COLLATE NOCASE,
            role TEXT NOT NULL CHECK (role IN ('admin', 'librarian')),
            expires_at TEXT NOT NULL,
            used_at TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX staff_invitation_expiration ON staff_invitations(expires_at)")
    conn.execute("""
        CREATE TABLE staff_password_resets (
            token_hash TEXT PRIMARY KEY,
            staff_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
            expires_at TEXT NOT NULL,
            used_at TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX staff_reset_expiration ON staff_password_resets(expires_at)")


def add_notification_system(conn):
    conn.execute("""
        CREATE TABLE notification_templates (
            kind TEXT PRIMARY KEY,
            subject_template TEXT NOT NULL,
            body_template TEXT NOT NULL,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.executemany(
        "INSERT INTO notification_templates (kind, subject_template, body_template) VALUES (?, ?, ?)",
        (
            ("due_soon", "Library reminder - due soon", "Hello {name},\n\nYour loan for {title} is due on {due_date}."),
            ("overdue", "Library reminder - overdue", "Hello {name},\n\nYour loan for {title} was due on {due_date}."),
            ("hold_ready", "Library hold ready for pickup", "Hello {name},\n\n{title} is ready for pickup at {branch} until {expires_at} UTC."),
            ("test", "Library notification test", "This is a test email from the Library Management System."),
        ),
    )
    conn.execute("""
        CREATE TABLE notification_delivery_log (
            log_id INTEGER PRIMARY KEY,
            kind TEXT NOT NULL,
            recipient TEXT NOT NULL,
            subject TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('sent', 'failed')),
            attempt INTEGER NOT NULL,
            error TEXT NOT NULL DEFAULT '',
            record_kind TEXT NOT NULL,
            record_id INTEGER,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX notification_log_recent ON notification_delivery_log(created_at DESC)")


def add_privacy_controls(conn):
    conn.execute("ALTER TABLE members ADD COLUMN deactivated_at TEXT")
    conn.execute("ALTER TABLE members ADD COLUMN anonymized_at TEXT")
    conn.execute("""
        CREATE TABLE member_privacy_actions (
            action_id INTEGER PRIMARY KEY,
            member_id INTEGER NOT NULL REFERENCES members(member_id),
            staff_id INTEGER REFERENCES users(user_id),
            action TEXT NOT NULL,
            reason TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX privacy_actions_by_member ON member_privacy_actions(member_id, created_at)")


def add_catalog_fts(conn):
    if getattr(conn, "backend", "sqlite") == "postgres":
        return
    conn.execute("""
        CREATE VIRTUAL TABLE catalog_fts USING fts5(
            book_id UNINDEXED, title, author, subject, isbn
        )
    """)
    conn.execute("""
        INSERT INTO catalog_fts (book_id, title, author, subject, isbn)
        SELECT book_id, title, author, subject, isbn FROM books
    """)
    conn.execute("""
        CREATE TRIGGER catalog_fts_insert AFTER INSERT ON books BEGIN
            INSERT INTO catalog_fts (book_id, title, author, subject, isbn)
            VALUES (NEW.book_id, NEW.title, NEW.author, NEW.subject, NEW.isbn);
        END
    """)
    conn.execute("""
        CREATE TRIGGER catalog_fts_update AFTER UPDATE OF title, author, subject, isbn ON books BEGIN
            DELETE FROM catalog_fts WHERE book_id = OLD.book_id;
            INSERT INTO catalog_fts (book_id, title, author, subject, isbn)
            VALUES (NEW.book_id, NEW.title, NEW.author, NEW.subject, NEW.isbn);
        END
    """)
    conn.execute("""
        CREATE TRIGGER catalog_fts_delete AFTER DELETE ON books BEGIN
            DELETE FROM catalog_fts WHERE book_id = OLD.book_id;
        END
    """)


def add_book_cover_metadata(conn):
    conn.execute("ALTER TABLE books ADD COLUMN cover_url TEXT NOT NULL DEFAULT ''")
    conn.execute("ALTER TABLE books ADD COLUMN metadata_source TEXT NOT NULL DEFAULT ''")
    conn.execute("ALTER TABLE books ADD COLUMN metadata_checked_at TEXT")


def add_branch_access(conn):
    conn.execute("""
        CREATE TABLE staff_branch_access (
            staff_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
            branch_id INTEGER NOT NULL REFERENCES branches(branch_id) ON DELETE CASCADE,
            can_view INTEGER NOT NULL DEFAULT 1 CHECK (can_view IN (0, 1)),
            can_edit INTEGER NOT NULL DEFAULT 1 CHECK (can_edit IN (0, 1) AND can_edit <= can_view),
            PRIMARY KEY (staff_id, branch_id)
        )
    """)
    conn.execute("CREATE INDEX staff_branch_access_by_branch ON staff_branch_access(branch_id, staff_id)")


def add_member_email_verification(conn):
    conn.execute("ALTER TABLE members ADD COLUMN email_verified_at TEXT")
    conn.execute("""
        CREATE TABLE member_email_verifications (
            token_hash TEXT PRIMARY KEY,
            member_id INTEGER NOT NULL REFERENCES members(member_id) ON DELETE CASCADE,
            email TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            used_at TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX member_email_verification_expiration ON member_email_verifications(expires_at)")


def add_renewal_requests(conn):
    conn.execute("""
        CREATE TABLE renewal_requests (
            request_id INTEGER PRIMARY KEY,
            borrow_id INTEGER NOT NULL REFERENCES borrowing(borrow_id),
            member_id INTEGER NOT NULL REFERENCES members(member_id),
            old_due_date TEXT NOT NULL,
            proposed_due_date TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'approved', 'denied', 'cancelled')),
            requested_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            reviewed_at TEXT,
            reviewed_by INTEGER REFERENCES users(user_id),
            review_note TEXT NOT NULL DEFAULT ''
        )
    """)
    conn.execute("CREATE UNIQUE INDEX one_pending_renewal_request ON renewal_requests(borrow_id) WHERE status = 'pending'")
    conn.execute("CREATE INDEX renewal_requests_by_status ON renewal_requests(status, requested_at)")


def add_fine_penalty_policies(conn):
    conn.execute("ALTER TABLE loan_policies ADD COLUMN grace_days INTEGER NOT NULL DEFAULT 0 CHECK (grace_days BETWEEN 0 AND 30)")
    conn.execute("ALTER TABLE loan_policies ADD COLUMN max_fee_cents INTEGER NOT NULL DEFAULT 0 CHECK (max_fee_cents BETWEEN 0 AND 1000000)")
    conn.execute("ALTER TABLE loan_policies ADD COLUMN lost_fee_cents INTEGER NOT NULL DEFAULT 0 CHECK (lost_fee_cents BETWEEN 0 AND 1000000)")
    conn.execute("ALTER TABLE loan_policies ADD COLUMN damaged_fee_cents INTEGER NOT NULL DEFAULT 0 CHECK (damaged_fee_cents BETWEEN 0 AND 1000000)")
    conn.execute("ALTER TABLE borrowing ADD COLUMN fine_grace_days INTEGER NOT NULL DEFAULT 0")
    conn.execute("ALTER TABLE borrowing ADD COLUMN fine_max_cents INTEGER NOT NULL DEFAULT 0")


def add_online_payment_sessions(conn):
    conn.execute("""
        CREATE TABLE online_payment_sessions (
            provider_session_id TEXT PRIMARY KEY,
            borrow_id INTEGER NOT NULL REFERENCES borrowing(borrow_id),
            member_id INTEGER NOT NULL REFERENCES members(member_id),
            provider TEXT NOT NULL,
            currency TEXT NOT NULL,
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'paid', 'failed', 'expired')),
            provider_payment_id TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX online_payment_sessions_by_member ON online_payment_sessions(member_id, created_at DESC)")


def add_report_schedules(conn):
    conn.execute("""
        CREATE TABLE report_schedules (
            schedule_id INTEGER PRIMARY KEY,
            staff_id INTEGER NOT NULL REFERENCES users(user_id),
            name TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('overdue', 'circulation', 'inventory')),
            format TEXT NOT NULL CHECK (format IN ('csv', 'xlsx')),
            frequency TEXT NOT NULL CHECK (frequency IN ('daily', 'weekly', 'monthly')),
            filters TEXT NOT NULL,
            next_run_at TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            last_run_at TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX report_schedules_due ON report_schedules(active, next_run_at)")


def add_export_jobs(conn):
    conn.execute("""
        CREATE TABLE export_jobs (
            job_id INTEGER PRIMARY KEY,
            staff_id INTEGER NOT NULL REFERENCES users(user_id),
            kind TEXT NOT NULL CHECK (kind IN ('overdue', 'circulation', 'inventory')),
            format TEXT NOT NULL CHECK (format IN ('csv', 'xlsx')),
            filters TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued'
                CHECK (status IN ('queued', 'running', 'completed', 'failed')),
            file_path TEXT,
            error TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            started_at TEXT,
            completed_at TEXT
        )
    """)
    conn.execute("CREATE INDEX export_jobs_by_staff ON export_jobs(staff_id, created_at DESC)")
    conn.execute("CREATE INDEX export_jobs_queue ON export_jobs(status, created_at)")


def add_staff_localization(conn):
    conn.execute("ALTER TABLE users ADD COLUMN locale TEXT NOT NULL DEFAULT 'en' CHECK (locale IN ('en', 'hi', 'es'))")
    conn.execute("ALTER TABLE users ADD COLUMN timezone TEXT NOT NULL DEFAULT 'UTC'")


def add_institution_branding(conn):
    conn.execute("""
        CREATE TABLE institution_branding (
            branding_id INTEGER PRIMARY KEY CHECK (branding_id = 1),
            name TEXT NOT NULL,
            logo_url TEXT NOT NULL DEFAULT '',
            primary_color TEXT NOT NULL,
            accent_color TEXT NOT NULL,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute(
        "INSERT INTO institution_branding (branding_id, name, primary_color, accent_color) VALUES (1, ?, ?, ?)",
        ("Library staff", "#245b7a", "#ffbf47"),
    )


def add_member_notification_preferences(conn):
    conn.execute("""
        CREATE TABLE member_notification_preferences (
            member_id INTEGER PRIMARY KEY REFERENCES members(member_id) ON DELETE CASCADE,
            email_due_soon INTEGER NOT NULL DEFAULT 1 CHECK (email_due_soon IN (0, 1)),
            email_overdue INTEGER NOT NULL DEFAULT 1 CHECK (email_overdue IN (0, 1)),
            email_hold_ready INTEGER NOT NULL DEFAULT 1 CHECK (email_hold_ready IN (0, 1)),
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)


def add_member_messaging(conn):
    conn.execute("ALTER TABLE members ADD COLUMN phone TEXT NOT NULL DEFAULT ''")
    conn.execute("ALTER TABLE member_notification_preferences ADD COLUMN sms_enabled INTEGER NOT NULL DEFAULT 0 CHECK (sms_enabled IN (0, 1))")
    conn.execute("ALTER TABLE member_notification_preferences ADD COLUMN whatsapp_enabled INTEGER NOT NULL DEFAULT 0 CHECK (whatsapp_enabled IN (0, 1))")


def add_notification_channels(conn):
    conn.execute("ALTER TABLE notification_delivery_log ADD COLUMN channel TEXT NOT NULL DEFAULT 'email' CHECK (channel IN ('email', 'sms', 'whatsapp'))")


def add_member_notification_inbox(conn):
    conn.execute("""
        CREATE TABLE member_notifications (
            notification_id INTEGER PRIMARY KEY,
            member_id INTEGER NOT NULL REFERENCES members(member_id) ON DELETE CASCADE,
            kind TEXT NOT NULL,
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            target_url TEXT NOT NULL DEFAULT '',
            source_key TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            read_at TEXT,
            UNIQUE(member_id, source_key)
        )
    """)
    conn.execute("CREATE INDEX member_notifications_inbox ON member_notifications(member_id, read_at, created_at DESC)")


def add_member_password_resets(conn):
    conn.execute("""
        CREATE TABLE member_password_resets (
            token_hash TEXT PRIMARY KEY,
            member_id INTEGER NOT NULL REFERENCES members(member_id) ON DELETE CASCADE,
            expires_at TEXT NOT NULL,
            used_at TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX member_password_reset_expiration ON member_password_resets(expires_at)")


def add_member_saved_searches(conn):
    conn.execute("""
        CREATE TABLE member_saved_searches (
            saved_search_id INTEGER PRIMARY KEY,
            member_id INTEGER NOT NULL REFERENCES members(member_id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            query TEXT NOT NULL DEFAULT '',
            author TEXT NOT NULL DEFAULT '',
            subject TEXT NOT NULL DEFAULT '',
            availability TEXT NOT NULL DEFAULT 'all' CHECK (availability IN ('all', 'available', 'unavailable')),
            sort TEXT NOT NULL DEFAULT 'title',
            branch_id INTEGER REFERENCES branches(branch_id),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX member_saved_searches_by_member ON member_saved_searches(member_id, created_at DESC)")
    conn.execute("""
        CREATE TABLE member_favorites (
            favorite_id INTEGER PRIMARY KEY,
            member_id INTEGER NOT NULL REFERENCES members(member_id) ON DELETE CASCADE,
            book_id INTEGER NOT NULL REFERENCES books(book_id) ON DELETE CASCADE,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(member_id, book_id)
        )
    """)
    conn.execute("CREATE INDEX member_favorites_by_member ON member_favorites(member_id, created_at DESC)")


def add_pickup_notification_details(conn):
    conn.execute(
        """UPDATE notification_templates
           SET body_template = 'Hello {name},\n\n{title} is ready for pickup at {branch} until {expires_at} UTC.\nPickup copy: {accession}. Please collect it at the library service desk.'
           WHERE kind = 'hold_ready'"""
    )


def add_member_localization(conn):
    conn.execute("ALTER TABLE members ADD COLUMN locale TEXT NOT NULL DEFAULT 'en' CHECK (locale IN ('en', 'hi', 'es'))")


def add_webhooks(conn):
    conn.execute("""
        CREATE TABLE webhook_subscriptions (
            subscription_id INTEGER PRIMARY KEY,
            url TEXT NOT NULL,
            secret TEXT NOT NULL,
            events TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            last_error TEXT NOT NULL DEFAULT ''
        )
    """)
    conn.execute("""
        CREATE TABLE webhook_deliveries (
            delivery_id INTEGER PRIMARY KEY,
            subscription_id INTEGER NOT NULL REFERENCES webhook_subscriptions(subscription_id) ON DELETE CASCADE,
            event_type TEXT NOT NULL,
            payload TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'sending', 'sent', 'failed')),
            attempts INTEGER NOT NULL DEFAULT 0,
            response_status INTEGER,
            error TEXT NOT NULL DEFAULT '',
            next_attempt_at TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            sent_at TEXT
        )
    """)
    conn.execute("CREATE INDEX webhook_delivery_queue ON webhook_deliveries(status, next_attempt_at, delivery_id)")


def add_passkeys_and_alerts(conn):
    conn.execute("""
        CREATE TABLE passkey_credentials (
            credential_id BLOB PRIMARY KEY,
            staff_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
            public_key BLOB NOT NULL,
            sign_count INTEGER NOT NULL DEFAULT 0,
            device_type TEXT NOT NULL DEFAULT '',
            backed_up INTEGER NOT NULL DEFAULT 0 CHECK (backed_up IN (0, 1)),
            transports TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            last_used_at TEXT
        )
    """)
    conn.execute("CREATE INDEX passkeys_by_staff ON passkey_credentials(staff_id)")
    conn.execute("""
        CREATE TABLE system_alerts (
            alert_id INTEGER PRIMARY KEY,
            kind TEXT NOT NULL,
            severity TEXT NOT NULL CHECK (severity IN ('info', 'warning', 'critical')),
            message TEXT NOT NULL,
            details TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            acknowledged_at TEXT,
            acknowledged_by INTEGER REFERENCES users(user_id)
        )
    """)
    conn.execute("CREATE INDEX system_alerts_open ON system_alerts(acknowledged_at, created_at)")


def add_catalog_merge_history(conn):
    """Keep an immutable record when duplicate catalog titles are merged."""
    conn.execute("""
        CREATE TABLE catalog_merge_history (
            merge_id INTEGER PRIMARY KEY,
            source_book_id INTEGER NOT NULL,
            target_book_id INTEGER NOT NULL REFERENCES books(book_id),
            source_snapshot TEXT NOT NULL,
            target_snapshot TEXT NOT NULL,
            copies_moved INTEGER NOT NULL DEFAULT 0,
            merged_by INTEGER NOT NULL REFERENCES users(user_id),
            reason TEXT NOT NULL,
            merged_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX catalog_merge_history_target ON catalog_merge_history(target_book_id, merged_at)")


def add_authority_records(conn):
    """Create controlled author and subject headings and link existing books."""
    conn.execute("""
        CREATE TABLE authority_records (
            authority_id INTEGER PRIMARY KEY,
            kind TEXT NOT NULL CHECK (kind IN ('author', 'subject')),
            heading TEXT NOT NULL,
            normalized_heading TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            created_by INTEGER REFERENCES users(user_id),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (kind, normalized_heading)
        )
    """)
    conn.execute("ALTER TABLE books ADD COLUMN author_authority_id INTEGER REFERENCES authority_records(authority_id)")
    conn.execute("ALTER TABLE books ADD COLUMN subject_authority_id INTEGER REFERENCES authority_records(authority_id)")
    conn.execute("CREATE INDEX books_by_authority ON books(author_authority_id, subject_authority_id)")

    for kind, book_column, authority_column in (
        ("author", "author", "author_authority_id"),
        ("subject", "subject", "subject_authority_id"),
    ):
        headings = conn.execute(
            f"SELECT DISTINCT {book_column} AS heading FROM books WHERE TRIM({book_column}) <> ''"
        ).fetchall()
        for row in headings:
            heading = " ".join(str(row["heading"]).strip().split())
            normalized = heading.casefold()
            conn.execute(
                "INSERT OR IGNORE INTO authority_records (kind, heading, normalized_heading) VALUES (?, ?, ?)",
                (kind, heading, normalized),
            )
            authority = conn.execute(
                "SELECT authority_id FROM authority_records WHERE kind = ? AND normalized_heading = ?",
                (kind, normalized),
            ).fetchone()
            conn.execute(
                f"UPDATE books SET {authority_column} = ? WHERE {book_column} = ?",
                (authority["authority_id"], row["heading"]),
            )


def add_institution_tenants(conn):
    """Create the institution workspace registry used by the admin control plane."""
    conn.execute("""
        CREATE TABLE institutions (
            institution_id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            locale TEXT NOT NULL DEFAULT 'en' CHECK (locale IN ('en', 'hi', 'es')),
            timezone TEXT NOT NULL DEFAULT 'UTC',
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    branding = conn.execute(
        "SELECT name FROM institution_branding WHERE branding_id = 1"
    ).fetchone()
    conn.execute(
        "INSERT INTO institutions (code, name) VALUES ('main', ?)",
        (branding["name"] if branding else "Library staff",),
    )


def add_permission_templates(conn):
    """Create reusable capability bundles for staff accounts."""
    conn.execute("""
        CREATE TABLE permission_templates (
            template_id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE COLLATE NOCASE,
            description TEXT NOT NULL DEFAULT '',
            created_by INTEGER REFERENCES users(user_id),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE TABLE permission_template_grants (
            template_id INTEGER NOT NULL REFERENCES permission_templates(template_id) ON DELETE CASCADE,
            permission TEXT NOT NULL CHECK (permission IN ('circulation', 'inventory', 'finance', 'reports')),
            PRIMARY KEY (template_id, permission)
        )
    """)
    conn.execute("ALTER TABLE users ADD COLUMN permission_template_id INTEGER REFERENCES permission_templates(template_id)")
    for name, description, permissions in (
        ("Circulation desk", "Issue, renew, and return items.", ("circulation",)),
        ("Inventory manager", "Maintain titles, copies, and stocktaking.", ("inventory",)),
        ("Library coordinator", "Manage circulation, inventory, and reports.", ("circulation", "inventory", "reports")),
    ):
        template_id = conn.execute(
            "INSERT INTO permission_templates (name, description) VALUES (?, ?)",
            (name, description),
        ).lastrowid
        conn.executemany(
            "INSERT INTO permission_template_grants (template_id, permission) VALUES (?, ?)",
            ((template_id, permission) for permission in permissions),
        )


def add_member_deletion_requests(conn):
    """Track member-requested account deletion and administrative review."""
    conn.execute("""
        CREATE TABLE member_deletion_requests (
            request_id INTEGER PRIMARY KEY,
            member_id INTEGER NOT NULL REFERENCES members(member_id) ON DELETE CASCADE,
            status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'rejected', 'completed')),
            reason TEXT NOT NULL DEFAULT '',
            requested_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            reviewed_by INTEGER REFERENCES users(user_id),
            reviewed_at TEXT,
            review_note TEXT NOT NULL DEFAULT '',
            completed_at TEXT
        )
    """)
    conn.execute("CREATE INDEX member_deletion_requests_status ON member_deletion_requests(status, requested_at DESC)")
    conn.execute("CREATE UNIQUE INDEX one_pending_deletion_request ON member_deletion_requests(member_id) WHERE status = 'pending'")


def add_offline_circulation_operations(conn):
    """Store idempotent responses for circulation requests replayed after reconnect."""
    conn.execute("""
        CREATE TABLE offline_circulation_operations (
            client_request_id TEXT PRIMARY KEY,
            operation TEXT NOT NULL CHECK (operation IN ('borrow', 'return')),
            response_json TEXT NOT NULL,
            status_code INTEGER NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX offline_circulation_created ON offline_circulation_operations(created_at)")


def add_notification_campaigns(conn):
    """Store consent-aware bulk SMS and WhatsApp campaigns and per-recipient outcomes."""
    conn.execute("""
        CREATE TABLE notification_campaigns (
            campaign_id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            channel TEXT NOT NULL CHECK (channel IN ('sms', 'whatsapp')),
            message TEXT NOT NULL,
            audience_type TEXT NOT NULL CHECK (audience_type IN ('all', 'member_type', 'class_name', 'department')),
            audience_value TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'sending', 'sent', 'partial', 'failed', 'empty')),
            recipient_count INTEGER NOT NULL DEFAULT 0,
            delivered_count INTEGER NOT NULL DEFAULT 0,
            failed_count INTEGER NOT NULL DEFAULT 0,
            created_by INTEGER REFERENCES users(user_id),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            sent_at TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE notification_campaign_recipients (
            delivery_id INTEGER PRIMARY KEY,
            campaign_id INTEGER NOT NULL REFERENCES notification_campaigns(campaign_id) ON DELETE CASCADE,
            member_id INTEGER NOT NULL REFERENCES members(member_id) ON DELETE CASCADE,
            recipient TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'sent', 'failed')),
            error TEXT NOT NULL DEFAULT '',
            sent_at TEXT,
            UNIQUE(campaign_id, member_id)
        )
    """)
    conn.execute("CREATE INDEX notification_campaigns_recent ON notification_campaigns(created_at DESC)")
    conn.execute("CREATE INDEX notification_campaign_recipients_status ON notification_campaign_recipients(campaign_id, status)")


def add_overdue_escalation_rules(conn):
    """Configure staff escalation thresholds and keep each escalation idempotent."""
    conn.execute("""
        CREATE TABLE overdue_escalation_rules (
            rule_id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            min_days_overdue INTEGER NOT NULL CHECK (min_days_overdue BETWEEN 1 AND 365),
            repeat_days INTEGER NOT NULL CHECK (repeat_days BETWEEN 0 AND 365),
            recipient_email TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
            created_by INTEGER REFERENCES users(user_id),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE TABLE overdue_escalation_deliveries (
            escalation_id INTEGER PRIMARY KEY,
            rule_id INTEGER NOT NULL REFERENCES overdue_escalation_rules(rule_id) ON DELETE CASCADE,
            borrow_id INTEGER NOT NULL REFERENCES borrowing(borrow_id) ON DELETE CASCADE,
            period INTEGER NOT NULL,
            recipient_email TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('sending', 'sent', 'failed')),
            attempts INTEGER NOT NULL DEFAULT 1,
            error TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(rule_id, borrow_id, period)
        )
    """)
    conn.execute("CREATE INDEX overdue_escalation_rules_enabled ON overdue_escalation_rules(enabled, min_days_overdue)")
    conn.execute("CREATE INDEX overdue_escalation_deliveries_recent ON overdue_escalation_deliveries(updated_at DESC)")


def add_digital_library(conn):
    """Link one managed digital edition to a catalog title and audit member access."""
    conn.execute("""
        CREATE TABLE digital_editions (
            digital_id INTEGER PRIMARY KEY,
            book_id INTEGER NOT NULL UNIQUE REFERENCES books(book_id) ON DELETE CASCADE,
            format TEXT NOT NULL CHECK (format IN ('pdf', 'epub', 'link')),
            resource_url TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            created_by INTEGER REFERENCES users(user_id),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE TABLE ebook_access_events (
            event_id INTEGER PRIMARY KEY,
            digital_id INTEGER NOT NULL REFERENCES digital_editions(digital_id) ON DELETE CASCADE,
            member_id INTEGER NOT NULL REFERENCES members(member_id) ON DELETE CASCADE,
            accessed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            ip_address TEXT NOT NULL DEFAULT '',
            user_agent TEXT NOT NULL DEFAULT ''
        )
    """)
    conn.execute("CREATE INDEX ebook_access_recent ON ebook_access_events(digital_id, accessed_at DESC)")


def add_policy_documents(conn):
    """Track uploaded documents attached to member-type loan policies."""
    conn.execute("""
        CREATE TABLE policy_documents (
            document_id INTEGER PRIMARY KEY,
            member_type TEXT NOT NULL REFERENCES loan_policies(member_type) ON DELETE CASCADE,
            label TEXT NOT NULL,
            original_filename TEXT NOT NULL,
            stored_filename TEXT NOT NULL UNIQUE,
            mime_type TEXT NOT NULL,
            size_bytes INTEGER NOT NULL CHECK (size_bytes BETWEEN 1 AND 2097152),
            sha256 TEXT NOT NULL,
            uploaded_by INTEGER REFERENCES users(user_id),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
        )
    """)
    conn.execute("CREATE INDEX policy_documents_member_type ON policy_documents(member_type, active, created_at DESC)")


def add_auth_sessions(conn):
    """Track signed-in browser sessions so users can review and revoke devices."""
    conn.execute("""
        CREATE TABLE auth_sessions (
            session_hash TEXT PRIMARY KEY,
            principal_type TEXT NOT NULL CHECK (principal_type IN ('staff', 'member')),
            staff_id INTEGER REFERENCES users(user_id) ON DELETE CASCADE,
            member_id INTEGER REFERENCES members(member_id) ON DELETE CASCADE,
            session_version INTEGER NOT NULL DEFAULT 0,
            user_agent TEXT NOT NULL DEFAULT '',
            ip_address TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            last_seen_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            revoked_at TEXT,
            CHECK ((principal_type = 'staff' AND staff_id IS NOT NULL AND member_id IS NULL)
                OR (principal_type = 'member' AND member_id IS NOT NULL AND staff_id IS NULL))
        )
    """)
    conn.execute("CREATE INDEX auth_sessions_staff ON auth_sessions(staff_id, revoked_at, last_seen_at DESC)")
    conn.execute("CREATE INDEX auth_sessions_member ON auth_sessions(member_id, revoked_at, last_seen_at DESC)")


def add_suspicious_login_alerts(conn):
    """Keep a private security alert when a principal signs in from a new context."""
    conn.execute("""
        CREATE TABLE suspicious_login_alerts (
            alert_id INTEGER PRIMARY KEY,
            principal_type TEXT NOT NULL CHECK (principal_type IN ('staff', 'member')),
            staff_id INTEGER REFERENCES users(user_id) ON DELETE CASCADE,
            member_id INTEGER REFERENCES members(member_id) ON DELETE CASCADE,
            ip_address TEXT NOT NULL DEFAULT '',
            user_agent TEXT NOT NULL DEFAULT '',
            reason TEXT NOT NULL CHECK (reason IN ('new_ip', 'new_device', 'new_ip_and_device')),
            details TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            acknowledged_at TEXT,
            acknowledged_by TEXT NOT NULL DEFAULT '',
            CHECK ((principal_type = 'staff' AND staff_id IS NOT NULL AND member_id IS NULL)
                OR (principal_type = 'member' AND member_id IS NOT NULL AND staff_id IS NULL))
        )
    """)
    conn.execute("CREATE INDEX suspicious_login_alerts_staff ON suspicious_login_alerts(staff_id, acknowledged_at, created_at DESC)")
    conn.execute("CREATE INDEX suspicious_login_alerts_member ON suspicious_login_alerts(member_id, acknowledged_at, created_at DESC)")


def add_api_keys(conn):
    """Store hashed integration credentials owned by staff accounts."""
    conn.execute("""
        CREATE TABLE api_keys (
            api_key_id INTEGER PRIMARY KEY,
            staff_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            key_prefix TEXT NOT NULL,
            key_hash TEXT NOT NULL UNIQUE,
            scopes TEXT NOT NULL DEFAULT 'catalog:read,members:read,history:read,stats:read',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            last_used_at TEXT,
            expires_at TEXT,
            revoked_at TEXT
        )
    """)
    conn.execute("CREATE INDEX api_keys_staff ON api_keys(staff_id, revoked_at, created_at DESC)")


def add_dashboard_widgets(conn):
    """Store per-staff dashboard widget visibility and order."""
    conn.execute("""
        CREATE TABLE staff_dashboard_widgets (
            staff_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
            widget_key TEXT NOT NULL CHECK (widget_key IN ('summary', 'quick_actions', 'attention', 'activity')),
            position INTEGER NOT NULL DEFAULT 0 CHECK (position BETWEEN 0 AND 99),
            visible INTEGER NOT NULL DEFAULT 1 CHECK (visible IN (0, 1)),
            PRIMARY KEY (staff_id, widget_key)
        )
    """)
    conn.execute("CREATE INDEX dashboard_widgets_order ON staff_dashboard_widgets(staff_id, visible, position)")


def add_retention_controls(conn):
    """Persist member retention policy settings and execution history."""
    conn.execute("""
        CREATE TABLE retention_policies (
            policy_id INTEGER PRIMARY KEY CHECK (policy_id = 1),
            member_inactive_days INTEGER NOT NULL DEFAULT 1095 CHECK (member_inactive_days BETWEEN 1 AND 3650),
            enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
            frequency TEXT NOT NULL DEFAULT 'manual' CHECK (frequency IN ('manual', 'daily', 'weekly')),
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_by INTEGER REFERENCES users(user_id),
            last_run_at TEXT
        )
    """)
    conn.execute("INSERT INTO retention_policies (policy_id) VALUES (1) ON CONFLICT(policy_id) DO NOTHING")
    conn.execute("""
        CREATE TABLE retention_runs (
            run_id INTEGER PRIMARY KEY,
            policy_id INTEGER NOT NULL REFERENCES retention_policies(policy_id),
            mode TEXT NOT NULL CHECK (mode IN ('preview', 'apply')),
            retention_days INTEGER NOT NULL,
            candidate_count INTEGER NOT NULL DEFAULT 0,
            anonymized_count INTEGER NOT NULL DEFAULT 0,
            started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            completed_at TEXT,
            actor_id INTEGER REFERENCES users(user_id)
        )
    """)
    conn.execute("CREATE INDEX retention_runs_recent ON retention_runs(started_at DESC)")


def add_final_audit_indexes(conn):
    """Cover the high-volume circulation and reservation dashboard lookups."""
    conn.execute("CREATE INDEX borrowing_active_due ON borrowing(return_date, voided_at, due_date)")
    conn.execute("CREATE INDEX borrowing_activity_date ON borrowing(borrow_date)")
    conn.execute("CREATE INDEX reservations_by_status_branch ON reservations(status, branch_id, book_id)")


def add_staff_tasks(conn):
    """Persist the shared staff task inbox and assignment workflow."""
    conn.execute("""
        CREATE TABLE staff_tasks (
            task_id INTEGER PRIMARY KEY,
            title TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            priority TEXT NOT NULL DEFAULT 'normal'
                CHECK (priority IN ('low', 'normal', 'high', 'urgent')),
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'in_progress', 'completed', 'dismissed')),
            assigned_staff_id INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
            created_by INTEGER NOT NULL REFERENCES users(user_id),
            due_at TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            completed_at TEXT,
            completed_by INTEGER REFERENCES users(user_id)
        )
    """)
    conn.execute("CREATE INDEX staff_tasks_inbox ON staff_tasks(status, assigned_staff_id, priority, due_at)")
    conn.execute("CREATE INDEX staff_tasks_recent ON staff_tasks(created_at DESC)")


MIGRATIONS = (
    add_staff_roles, add_book_copies, add_circulation_history, add_loan_policies, add_import_batches,
    add_member_profiles, add_reminders, add_staff_audit, add_catalog_metadata, add_member_portal,
    add_reservations, add_report_inventory_dates, add_stocktaking, add_fine_payments, add_acquisitions, add_semesters, add_institutional_identities, add_branches, add_login_security, add_staff_mfa, add_staff_permissions, add_staff_account_tokens, add_notification_system, add_privacy_controls, add_catalog_fts, add_book_cover_metadata, add_branch_access, add_member_email_verification, add_renewal_requests, add_fine_penalty_policies, add_online_payment_sessions, add_report_schedules, add_export_jobs, add_staff_localization, add_institution_branding, add_member_notification_preferences, add_member_messaging, add_notification_channels, add_member_notification_inbox, add_member_password_resets, add_member_saved_searches, add_pickup_notification_details, add_member_localization, add_webhooks, add_passkeys_and_alerts, add_catalog_merge_history, add_authority_records, add_institution_tenants, add_permission_templates, add_member_deletion_requests, add_offline_circulation_operations, add_notification_campaigns, add_overdue_escalation_rules, add_digital_library, add_policy_documents, add_auth_sessions, add_suspicious_login_alerts, add_api_keys, add_dashboard_widgets, add_retention_controls, add_final_audit_indexes, add_staff_tasks,
)


def _create_postgres_tables(conn):
    conn.execute("BEGIN")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS books (
            book_id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            author TEXT NOT NULL,
            available_copies INTEGER NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS members (
            member_id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            email TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS borrowing (
            borrow_id INTEGER PRIMARY KEY,
            member_id INTEGER REFERENCES members(member_id),
            book_id INTEGER REFERENCES books(book_id),
            borrow_date TEXT,
            return_date TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS latefee (
            borrow_id INTEGER PRIMARY KEY,
            date TEXT NOT NULL,
            fees INTEGER
        )
    """)
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > len(MIGRATIONS):
        raise RuntimeError("This database requires a newer application version.")
    for number, migration in enumerate(MIGRATIONS[version:], start=version + 1):
        migration(conn)
        conn.execute(f"PRAGMA user_version = {number}")


def create_tables(path=None):
    database = path or os.environ.get("LIBRARY_DATABASE") or DEFAULT_DATABASE
    if is_postgresql_database(database):
        with closing(connect_db(database)) as conn, conn:
            _create_postgres_tables(conn)
        return
    path = Path(database)
    path.parent.mkdir(parents=True, exist_ok=True)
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
        if version < len(MIGRATIONS):
            from .services.migrations import create_pre_migration_backup
            create_pre_migration_backup(path, version)
        for number, migration in enumerate(MIGRATIONS[version:], start=version + 1):
            migration(conn)
            conn.execute(f"PRAGMA user_version = {number}")


if __name__ == "__main__":
    create_tables()
