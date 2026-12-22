# Library Management System

A staff-operated library system for schools, colleges, and libraries. It tracks physical copies, member records, loans, returns, loan rules, and circulation history.

## Run locally

Use Python 3.11 or newer. Create a virtual environment with `python -m venv .venv`, then activate it with `.\.venv\Scripts\Activate.ps1` in PowerShell or `source .venv/bin/activate` on macOS and Linux.

```sh
python -m pip install -r backend/requirements.txt
python -m flask --app app init-db
python -m flask --app app create-staff
python -m flask --app app run
```

Open http://127.0.0.1:5000 and sign in. The default local database is `instance/library.db`. Use `LIBRARY_DATABASE` to select another database.

## Project layout

The application is organized into separate `backend/` and `frontend/` folders. The backend owns Python code, routes, services, workers, and dependencies. The frontend owns Jinja templates, static CSS/JavaScript, and Playwright browser tests.

```text
.
├── backend/
│   ├── library_app/    # Flask application, routes, services, and workers
│   └── requirements.txt # Backend Python dependencies
├── frontend/
│   ├── static/         # CSS and JavaScript assets
│   ├── templates/      # Jinja templates
│   └── tests/e2e/      # Playwright browser tests
├── tests/              # Shared Python test suite
├── Dockerfile          # Production image
└── compose.yaml        # Web and worker services
```

The root `app.py`, `serve.py`, `wsgi.py`, and `requirements.txt` files are compatibility entry points. New backend code should import from `backend.library_app.app`, `backend.library_app.routes`, `backend.library_app.services`, or `backend.library_app.workers`.

The application supports SQLite for local development and PostgreSQL for production. Set `LIBRARY_DATABASE` to a `postgresql://` or `postgres://` URL before running `init-db`; the PostgreSQL adapter and schema migration path are included in the pinned dependencies.

Before upgrading an existing SQLite database, the migration runner creates an integrity-checked snapshot under `backups/migrations/`. To restore one into a new database, run `python -m backend.library_app.workers.maintenance rollback backups/migrations/<snapshot>.sqlite3 --destination instance/rollback.db` and point a test instance at the restored file before switching production traffic.

## Staff workflow

- An administrator creates librarian accounts from **Staff accounts**. Only admins manage accounts, loan rules, imports, copy withdrawals, checkout corrections, and member deactivation.
- From **Add Book**, add a title and its initial copies. Use **Manage copies** to assign more accession numbers or update shelf locations.
- Check out by library ID or school ID and copy accession. Return by accession or loan ID. The borrowing history links to loan details, renewals, and audited checkout corrections.
- **Loan rules** controls lending days, limits, renewals, and fines for General, Student, and Staff memberships. New installations default to 14 days, 5 open loans, 1 renewal, and zero fines. Loan dates follow the server's local calendar.
- Use **Import records** to preview CSV or Excel .xlsx data before confirming. **Validate dry run** checks the same rows without creating an import batch or changing records. Import books before copies. Write IDs as text in Excel to keep leading zeros.
- Member profiles support institutional ID, type, class, section, department, and expiry. Inactive or expired members can return existing loans.

## Deploy one private installation per institution

Set a distinct Compose project name per institution. Each project has its own database and backup volumes. Set a unique port for each project on a shared host.

1. Copy `.env.example` to `.env`. Generate a random value for `LIBRARY_SECRET_KEY` with `python -c "import secrets; print(secrets.token_hex(32))"`. Store it privately.
2. Configure a private HTTPS reverse proxy to the loopback port in `.env`. Require HTTPS for session cookies. Restrict access to the institution's network and apply login request throttling at the proxy. The Compose port binds to `127.0.0.1`. To test on the same machine over HTTP, set `LIBRARY_SECURE_COOKIE=0` for that local test only.
3. Create the first administrator and start the services.

```sh
docker compose -p library-school-a run --build --rm web python -m flask --app app create-staff
docker compose -p library-school-a up --build -d
```

The web container runs Waitress. For a native installation, set `LIBRARY_SECRET_KEY`, `LIBRARY_DATABASE`, and `LIBRARY_SECURE_COOKIE=1` and run `python serve.py` behind the same private HTTPS proxy. The default native listener is `127.0.0.1:8000`. Frontend assets are served locally with no runtime CDN dependency.

For the production release checklist, required environment variables, reverse-proxy guidance, and recovery steps, see [`DEPLOYMENT.md`](DEPLOYMENT.md).

### Back up and restore

The Compose backup service takes an encrypted, integrity-checked SQLite snapshot at startup and every 24 hours by default. Set `LIBRARY_BACKUP_KEY` to a Fernet key, `LIBRARY_BACKUP_HOURS` for the interval, and `LIBRARY_BACKUP_RETENTION_DAYS` for retention. The backup service mirrors encrypted files to the `/offsite` volume; mount that volume to protected off-host storage in production. For a native installation, run `python -m backend.library_app.workers.maintenance backup --directory backups --mirror-directory offsite --interval-hours 24` with `LIBRARY_BACKUP_KEY` set.

```sh
docker compose -p library-school-a cp backup:/backup/. ./backups
python -m backend.library_app.workers.maintenance restore backups/library-TIMESTAMP.sqlite3.enc --destination instance/restore-test.db
```

Point a separate test installation at the restored file and verify login, inventory, member records, and open loans. Keep a protected copy of backups outside the deployment host. Restore refuses to replace an existing database. To recover a Compose installation from a snapshot already in its backup volume, stop both services and restore into a new file.

```sh
docker compose -p library-school-a stop web backup holds reminders
docker compose -p library-school-a run --rm web python -m backend.library_app.workers.maintenance restore /backup/library-TIMESTAMP.sqlite3 --destination /data/recovered.db
```

Set `LIBRARY_DATABASE_FILE=recovered.db` in `.env` and start the services again.

### Upgrade from the old repository database

The previously tracked `library.db` is no longer shipped. If you have existing data, copy it into a new instance with `python -m backend.library_app.workers.maintenance restore library.db` before initialization. If your new database already exists, choose a different destination and set `LIBRARY_DATABASE` to that file. Run `init-db` to upgrade the restored database.

Previously registered staff start inactive because the old application allowed public signup. After verifying the account owner, provision a new administrator or use `create-staff --reset` to activate a specific legacy account with a new password. Older open loans get a due date 14 days after checkout and a zero fine rate when upgraded.

## Overdue email

Administrators configure due-soon and overdue reminders from **Overdue**. Both are disabled initially. To enable email, set `LIBRARY_SMTP_HOST`, `LIBRARY_SMTP_FROM`, and any required SMTP credentials in the private deployment environment. Set `LIBRARY_SMTP_MODE=ssl` for implicit TLS or use the default STARTTLS. Run `python -m backend.library_app.workers.reminders` to preview eligible loans. Schedule `python -m backend.library_app.workers.reminders --send` or enable the Compose `email` profile for hourly delivery. Review delivery status from the overdue screen.

Members can opt into SMS or WhatsApp reminders from **Email preferences** after adding an international-format phone number. Configure `LIBRARY_TWILIO_ACCOUNT_SID`, `LIBRARY_TWILIO_AUTH_TOKEN`, `LIBRARY_TWILIO_FROM`, and optionally `LIBRARY_TWILIO_WHATSAPP_FROM` to enable Twilio delivery. Every channel attempt is written to the notification delivery log; use the admin **Overdue** screen to send a test message.

Administrators can register HTTPS webhook endpoints from **Webhooks** for `loan.checked_out`, `loan.returned`, or all events. Each JSON request includes an `X-Library-Signature: sha256=...` HMAC header. Run `python -m backend.library_app.workers.webhooks` on a schedule to deliver the durable queue with retries.

## Member privacy

Administrators can export an individual member as JSON or CSV, archive the account, or irreversibly anonymize personal data after confirming `ANONYMIZE`. Set `LIBRARY_MEMBER_RETENTION_DAYS` (default 1,095 days) and schedule `python -m backend.library_app.workers.privacy` to anonymize inactive members past the retention period. Historical loans remain linked to an anonymized member so circulation reports stay consistent.

## Member reservations

An admin sets a portal password from the member's record. Readers can sign in through the online catalog, reserve a title, and check or cancel holds in **My reservations**. The next eligible reader gets a two-day pickup window when a copy becomes available. The Compose holds worker expires unclaimed reservations every 15 minutes. On a native installation run `python -m backend.library_app.workers.reservations --interval-minutes 15`. The optional email worker also sends pickup notices to members with email addresses.

## Desk scanning and reports

Open **Labels** to print inventory labels and member cards, or print a single card from the member's record. On checkout, select the scanner options and scan the member card followed by the book copy. A keyboard-wedge scanner can submit each scan with Enter. On return, scan the copy label.

**Reports** exports overdue loans, circulation, and inventory to CSV or Excel. Filter by date, class, or department. Inventory group filters match the current borrower. Older copies have no recorded added date. **Audit log** shows staff checkout, return, renewal, correction, waiver, and lost-copy actions.

Administrators can create daily, weekly, or monthly custom report schedules from **Scheduled reports**. Run `python -m backend.library_app.workers.reports --directory reports` from a scheduler; due files are written as CSV or Excel and the next run is advanced only after successful rendering.

Large report downloads can be queued from the Reports page. Run `python -m backend.library_app.workers.exports --directory exports` to process queued export jobs; staff can monitor their status in **Export jobs**.

Set `LIBRARY_REDIS_URL=redis://localhost:6379/0` to publish export jobs to Redis. The worker consumes Redis job IDs and still falls back to the durable SQLite/PostgreSQL queue if Redis is unavailable. Check `/queuez` for queue connectivity; `docker compose up` includes a Redis service and a continuously running export worker.

Before launch, run `python -m backend.library_app.workers.preflight --json`. It checks database migrations, production secret and HTTPS requirements, backup encryption, OIDC completeness, WebAuthn origin, and optional Redis availability. The same non-mutating result is available at `/preflight`; it returns HTTP 503 when blocking production checks fail.

SSO role mapping reads the claim named by `LIBRARY_OIDC_ROLE_CLAIM` and maps values using the JSON object in `LIBRARY_OIDC_ROLE_MAP`, for example `{"library-admin":"admin","library-staff":"librarian"}`. Passkeys use the WebAuthn standard and require `LIBRARY_WEBAUTHN_RP_ID` and `LIBRARY_WEBAUTHN_ORIGIN` to match the production hostname. Unexpected server exceptions are persisted under **Alerts** with request IDs so administrators can acknowledge incidents.

## School or college integration

Use **School integration** to preview or synchronize school exports by institutional ID. Use the header `institution_id,name,member_type,email,class_name,section,department,expires_on,active`. Only the first three columns are required. Keep identifiers as text, use `student` or `staff` for member type, and explicitly mark deactivations with `active=0`. Staff roster entries are borrower profiles. Staff application roles are assigned separately.

An institution can schedule a roster export to a private file and run `python -m flask --app app sync-roster /path/roster.csv --staff-email admin@example.edu --apply`. Omit `--apply` to preview.

To enable OpenID Connect, set `LIBRARY_OIDC_ISSUER`, `LIBRARY_OIDC_CLIENT_ID`, `LIBRARY_OIDC_CLIENT_SECRET`, and the registered HTTPS `LIBRARY_OIDC_CALLBACK` ending in `/institution/callback`. Use an Authorization Code client with PKCE support and the institution's tenant-specific issuer. In **School integration**, link the provider's stable subject to an existing active member or staff ID. The application uses the existing staff role and does not provision staff access from claims. Test the callback against the customer's identity provider before rollout.

## Inventory, finance, acquisitions, and textbooks

- **Stocktaking** creates a shelf snapshot. Scan copies and reconcile discrepancies explicitly. The copy page can restore repaired or recovered copies.
- **Fines** shows charges, recorded payments, waivers, and balances. Staff can record an offline payment and print its receipt from the loan. Administrators can waive the remaining balance or disable new fines for the institution.
- Members can use **Pay online** on an outstanding fine when Stripe Checkout is configured. Set `LIBRARY_STRIPE_SECRET_KEY`, `LIBRARY_STRIPE_WEBHOOK_SECRET`, and `LIBRARY_PAYMENT_CURRENCY`, register `/payments/stripe/webhook` in Stripe, and keep webhook delivery enabled so settlement is confirmed server-side. The return page never marks a payment paid without provider verification.
- **Acquisitions** records supplier and donor requests, partial deliveries, and actual costs. Receiving creates catalog copies with the supplied accession numbers.
- **Semesters** issues one copy of a selected title per eligible student in a class and section, using the term end as the due date unless membership ends earlier. Collect copies from a scan list and export student clearance.

## Branches and campuses

Existing inventory and historical circulation migrate to **Main library**. Create branch codes from **Branches** and choose an owning branch when adding, importing, or receiving copies. Copy import accepts optional `branch_code`. Start transfers from **Manage copies** and confirm receipt from **Branches**. An in-transit copy stays unavailable until it is received or the transfer is cancelled. Reservations use a pickup branch. Inventory reports filter by current owning branch, while overdue and circulation reports filter by checkout branch.

## Tests

```sh
python -m unittest discover -s tests -v
```

Every push and pull request runs the Python matrix, migration/backup checks, Docker build, and Trivy scan through GitHub Actions. A version tag such as `v1.0.0` publishes the verified image to GitHub Container Registry as `ghcr.io/<owner>/<repository>`.

### End-to-end browser tests

Install Node.js, then install the pinned Playwright test runner and Chromium from `frontend/`:

```sh
cd frontend
npm ci
npx playwright install chromium
npm run test:e2e
```

The suite starts a disposable Flask server with seeded test data, checks the public catalog search, signs in as staff, verifies the dashboard, and exercises the responsive staff navigation. Use `npm run test:e2e:ui` for interactive debugging. CI installs Chromium system dependencies and runs the same suite on every change.
