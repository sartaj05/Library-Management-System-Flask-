import hashlib
import os
import secrets
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta, timezone

from flask import Blueprint, abort, current_app, g, redirect, render_template, request, send_file, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from .branching import owning_branch
from .circulation import CirculationError, available_copy, renewal_due_date
from ..database import connect_db
from .finance import receipt_record
from .members import eligibility_error, save_member
from .reservations import refresh_title, refresh_waitlists
from ..i18n import SUPPORTED_LOCALES
from ..services.email_verification import create_member_email_token, verify_member_email
from ..services.calendar import reservation_calendar
from ..services.documents import document_path
from ..services.sessions import issue_session, revoke_session, session_hash
from ..services.login_alerts import record_suspicious_login
from ..services.mailer import send_email
from ..services.member_notifications import sync_member_notifications
from ..services.payments import PaymentProviderError, StripeCheckoutProvider
from ..services.library import checkout_book

portal = Blueprint("portal", __name__)


def _member_reset_hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _member_reset_expiry():
    return (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()


def _self_checkout_actor(conn):
    conn.execute("""
        INSERT OR IGNORE INTO users (username, email, password_hash, role, active)
        VALUES ('self-checkout', 'self-checkout@system.invalid', '!system-account', 'admin', 0)
    """)
    return conn.execute("SELECT user_id FROM users WHERE username = 'self-checkout'").fetchone()["user_id"]


@portal.route("/member/sign-in", methods=("GET", "POST"))
def sign_in():
    if request.method == "GET":
        if g.member:
            return redirect(url_for("portal.dashboard"))
        return render_template("portal-sign-in.html")
    identity = request.form.get("identity", "").strip()
    password = request.form.get("password", "")
    by_school = request.form.get("kind") == "institution"
    member = None
    if 1 <= len(identity) <= 64 and 1 <= len(password) <= 256 and (by_school or identity.isascii() and identity.isdecimal()):
        lookup = "m.institution_id" if by_school else "m.member_id"
        with closing(connect_db(current_app.config["DATABASE"])) as conn:
            member = conn.execute(f"""
                SELECT m.member_id, c.session_version, c.password_hash
                FROM members m JOIN member_credentials c USING (member_id)
                WHERE {lookup} = ? AND m.active = 1
            """, (identity,)).fetchone()
    if not member or not check_password_hash(member["password_hash"], password):
        return render_template("portal-sign-in.html", error="Invalid member ID or password."), 401

    session.clear()
    session.permanent = True
    session["member_id"] = member["member_id"]
    session["member_version"] = member["session_version"]
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        session["auth_session"] = issue_session(
            conn, "member", member["member_id"], member["session_version"], request.user_agent.string, request.remote_addr
        )
        record_suspicious_login(
            conn, "member", member["member_id"], request.user_agent.string, request.remote_addr, session["auth_session"]
        )
    reserve_book = request.args.get("reserve", type=int)
    if reserve_book and 0 < reserve_book < 10**18:
        return redirect(url_for("portal.reserve", book_id=reserve_book, branch_id=request.args.get("branch_id", type=int)))
    return redirect(url_for("portal.dashboard"))


@portal.route("/member/password-reset", methods=("GET", "POST"))
def request_password_reset():
    if request.method == "GET":
        return render_template("member-password-reset.html", mode="request")

    identity = request.form.get("identity", "").strip()
    token = secrets.token_urlsafe(32)
    member = None
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        member = conn.execute(
            """SELECT member_id, email FROM members
               WHERE active = 1 AND (
                   LOWER(email) = LOWER(?) OR CAST(member_id AS TEXT) = ? OR institution_id = ?
               )""",
            (identity, identity, identity),
        ).fetchone()
        if member:
            conn.execute(
                "INSERT INTO member_password_resets (token_hash, member_id, expires_at) VALUES (?, ?, ?)",
                (_member_reset_hash(token), member["member_id"], _member_reset_expiry()),
            )

    if member and member["email"] and os.environ.get("LIBRARY_SMTP_HOST") and os.environ.get("LIBRARY_SMTP_FROM"):
        link = url_for("portal.complete_password_reset", token=token, _external=True)
        send_email(member["email"], "Library member password reset", f"Reset your library password here: {link}\nThis link expires in one hour.")

    reset_url = None
    if member and current_app.testing:
        reset_url = url_for("portal.complete_password_reset", token=token, _external=True)
    return render_template("member-password-reset.html", mode="sent", reset_url=reset_url)


@portal.route("/member/password-reset/<token>", methods=("GET", "POST"))
def complete_password_reset(token):
    if not 32 <= len(token) <= 128:
        return render_template("member-password-reset.html", mode="invalid"), 410
    token_hash = _member_reset_hash(token)
    if request.method == "GET":
        with closing(connect_db(current_app.config["DATABASE"])) as conn:
            reset = conn.execute(
                "SELECT 1 FROM member_password_resets WHERE token_hash = ? AND used_at IS NULL AND expires_at > CURRENT_TIMESTAMP",
                (token_hash,),
            ).fetchone()
        if reset is None:
            return render_template("member-password-reset.html", mode="invalid"), 410
        return render_template("member-password-reset.html", mode="reset", token=token)

    password = request.form.get("password", "")
    confirmation = request.form.get("password_confirmation", "")
    if not isinstance(password, str) or not 12 <= len(password) <= 256:
        return render_template("member-password-reset.html", mode="reset", token=token, error="Choose a password of 12 to 256 characters."), 400
    if password != confirmation:
        return render_template("member-password-reset.html", mode="reset", token=token, error="The passwords do not match."), 400

    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        reset = conn.execute(
            "SELECT member_id FROM member_password_resets WHERE token_hash = ? AND used_at IS NULL AND expires_at > CURRENT_TIMESTAMP",
            (token_hash,),
        ).fetchone()
        if reset is None:
            return render_template("member-password-reset.html", mode="invalid"), 410
        changed = conn.execute(
            "UPDATE member_credentials SET password_hash = ?, session_version = session_version + 1 WHERE member_id = ?",
            (generate_password_hash(password), reset["member_id"]),
        )
        if not changed.rowcount:
            conn.execute(
                "INSERT INTO member_credentials (member_id, password_hash) VALUES (?, ?)",
                (reset["member_id"], generate_password_hash(password)),
            )
        conn.execute("UPDATE member_password_resets SET used_at = CURRENT_TIMESTAMP WHERE token_hash = ?", (token_hash,))
    session.clear()
    return render_template("member-password-reset.html", mode="complete")


@portal.get("/member")
def dashboard():
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        sync_member_notifications(conn, g.member["member_id"])
        loans = conn.execute("""
            SELECT l.*, COALESCE(b.title, '(Archived title)') AS title, c.accession,
                   f.balance_cents, f.waived_at, rr.request_id AS renewal_request_id,
                   rr.status AS renewal_request_status
            FROM borrowing l LEFT JOIN books b USING (book_id)
            LEFT JOIN book_copies c USING (copy_id)
            LEFT JOIN fine_balances f USING (borrow_id)
            LEFT JOIN renewal_requests rr ON rr.borrow_id = l.borrow_id AND rr.status = 'pending'
            WHERE l.member_id = ? ORDER BY l.borrow_id DESC
        """, (g.member["member_id"],)).fetchall()
        total = sum(loan["balance_cents"] or 0 for loan in loans) / 100
        receipts = conn.execute("""
            SELECT p.* FROM fine_payments p JOIN borrowing l USING (borrow_id)
            WHERE l.member_id = ? ORDER BY p.payment_id DESC
        """, (g.member["member_id"],)).fetchall()
        payment_sessions = conn.execute("""
            SELECT s.*, l.borrow_id, COALESCE(b.title, '(Archived title)') AS title
            FROM online_payment_sessions s JOIN borrowing l USING (borrow_id)
            LEFT JOIN books b USING (book_id)
            WHERE s.member_id = ? ORDER BY s.created_at DESC LIMIT 10
        """, (g.member["member_id"],)).fetchall()
        policy = conn.execute(
            "SELECT loan_limit, renewal_limit FROM loan_policies WHERE member_type = ?",
            (g.member["member_type"],),
        ).fetchone()
        loan_limit = policy["loan_limit"] if policy else 5
        renewal_limit = policy["renewal_limit"] if policy else 1
        open_loan_count = sum(
            1 for loan in loans if not loan["return_date"] and not loan["voided_at"]
        )
        unread_count = conn.execute(
            "SELECT COUNT(*) FROM member_notifications WHERE member_id = ? AND read_at IS NULL",
            (g.member["member_id"],),
        ).fetchone()[0]
        preferred_subjects = conn.execute(
            """SELECT b.subject, COUNT(*) AS matches
               FROM books b
               WHERE TRIM(b.subject) <> '' AND b.book_id IN (
                   SELECT book_id FROM borrowing WHERE member_id = ?
                   UNION
                   SELECT book_id FROM member_favorites WHERE member_id = ?
               )
               GROUP BY b.subject ORDER BY matches DESC, b.subject LIMIT 3""",
            (g.member["member_id"], g.member["member_id"]),
        ).fetchall()
        subjects = [row["subject"] for row in preferred_subjects]
        subject_filter = ""
        recommendation_params = [g.member["member_id"], g.member["member_id"]]
        if subjects:
            subject_filter = " AND b.subject IN (" + ", ".join("?" for _ in subjects) + ")"
            recommendation_params.extend(subjects)
        recommendations = conn.execute(
            f"""SELECT b.book_id, b.title, b.author, b.subject, b.cover_url,
                       COUNT(CASE WHEN c.status = 'available' THEN 1 END) AS available
                FROM books b LEFT JOIN book_copies c ON c.book_id = b.book_id
                WHERE TRIM(b.subject) <> ''
                  AND b.book_id NOT IN (
                      SELECT book_id FROM borrowing
                      WHERE member_id = ? AND return_date IS NULL AND voided_at IS NULL
                  )
                  AND b.book_id NOT IN (
                      SELECT book_id FROM member_favorites WHERE member_id = ?
                  )
                  {subject_filter}
                GROUP BY b.book_id
                ORDER BY available DESC, b.title LIMIT 6""",
            recommendation_params,
        ).fetchall()
    return render_template("portal.html", loans=loans, balance=total, receipts=receipts,
                           payment_sessions=payment_sessions, today=date.today().isoformat(),
                           eligible=not eligibility_error(g.member), unread_count=unread_count,
                           recommendations=recommendations, recommendation_subjects=subjects,
                           open_loan_count=open_loan_count, loan_limit=loan_limit,
                           remaining_loan_slots=max(0, loan_limit - open_loan_count),
                           renewal_limit=renewal_limit)


@portal.get("/member/policies")
def member_policies():
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        policy = conn.execute(
            "SELECT * FROM loan_policies WHERE member_type = ?", (g.member["member_type"],)
        ).fetchone()
        attachments = conn.execute(
            "SELECT * FROM policy_documents WHERE member_type = ? AND active = 1 ORDER BY created_at DESC, document_id DESC",
            (g.member["member_type"],),
        ).fetchall()
    return render_template("member-policies.html", policy=policy, attachments=attachments)


@portal.get("/member/sessions")
def member_sessions():
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        records = conn.execute(
            """SELECT session_hash, user_agent, ip_address, created_at, last_seen_at, revoked_at
               FROM auth_sessions WHERE principal_type = 'member' AND member_id = ?
               ORDER BY revoked_at IS NULL DESC, last_seen_at DESC""",
            (g.member["member_id"],),
        ).fetchall()
    return render_template("member-sessions.html", sessions=records,
                           current_hash=session_hash(session.get("auth_session", "")))


@portal.post("/member/sessions/<session_id>/revoke")
def revoke_member_session(session_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        revoke_session(conn, session_id, "member", g.member["member_id"])
    if session_hash(session.get("auth_session", "")) == session_id:
        session.clear()
        return redirect(url_for("portal.sign_in"))
    return redirect(url_for("portal.member_sessions"))


@portal.post("/member/sessions/revoke-others")
def revoke_other_member_sessions():
    current = session_hash(session.get("auth_session", ""))
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        conn.execute(
            "UPDATE auth_sessions SET revoked_at = CURRENT_TIMESTAMP WHERE principal_type = 'member' AND member_id = ? AND session_hash <> ? AND revoked_at IS NULL",
            (g.member["member_id"], current),
        )
    return redirect(url_for("portal.member_sessions"))


@portal.get("/member/login-alerts")
def member_login_alerts():
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        alerts = conn.execute(
            """SELECT alert_id, ip_address, user_agent, reason, created_at, acknowledged_at
               FROM suspicious_login_alerts
               WHERE principal_type = 'member' AND member_id = ?
               ORDER BY acknowledged_at IS NULL DESC, created_at DESC, alert_id DESC""",
            (g.member["member_id"],),
        ).fetchall()
    return render_template("member-login-alerts.html", alerts=alerts)


@portal.post("/member/login-alerts/<int:alert_id>/acknowledge")
def acknowledge_member_login_alert(alert_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        changed = conn.execute(
            """UPDATE suspicious_login_alerts
               SET acknowledged_at = CURRENT_TIMESTAMP, acknowledged_by = ?
               WHERE alert_id = ? AND principal_type = 'member' AND member_id = ?""",
            (f"member:{g.member['member_id']}", alert_id, g.member["member_id"]),
        )
        if not changed.rowcount:
            abort(404)
    return redirect(url_for("portal.member_login_alerts"))


@portal.get("/member/policies/attachments/<int:document_id>")
def member_policy_attachment(document_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        attachment = conn.execute(
            """SELECT * FROM policy_documents
               WHERE document_id = ? AND member_type = ? AND active = 1""",
            (document_id, g.member["member_type"]),
        ).fetchone()
    if attachment is None:
        abort(404)
    try:
        path = document_path(current_app.config, attachment["stored_filename"])
    except FileNotFoundError:
        abort(404)
    return send_file(path, mimetype=attachment["mime_type"], as_attachment=True,
                     download_name=attachment["original_filename"])


@portal.route("/member/self-checkout/<int:book_id>", methods=("GET", "POST"))
def self_checkout(book_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        raw_branch = request.form.get("branch_id") if request.method == "POST" else request.args.get("branch_id")
        try:
            branch_id = owning_branch(conn, raw_branch, "view") if raw_branch else None
        except ValueError as exc:
            abort(400, str(exc))
        book = conn.execute(
            "SELECT book_id, title, author, subject FROM books WHERE book_id = ?", (book_id,)
        ).fetchone()
        if book is None:
            abort(404)
        if request.method == "GET":
            copy = available_copy(conn, book_id, g.member["member_id"], branch_id)
            branches = conn.execute("""
                SELECT DISTINCT br.branch_id, br.name FROM branches br
                JOIN book_copies c USING (branch_id)
                WHERE c.book_id = ? AND c.status <> 'withdrawn' ORDER BY br.name
            """, (book_id,)).fetchall()
            return render_template("member-self-checkout.html", book=book, copy=copy,
                                   branches=branches, selected=branch_id)

        member = conn.execute("SELECT * FROM members WHERE member_id = ?", (g.member["member_id"],)).fetchone()
        if message := eligibility_error(member):
            abort(409, message)
        copy = available_copy(conn, book_id, member["member_id"], branch_id)
        if copy is None:
            abort(409, "This title is not available for self-checkout at the selected branch.")
        try:
            result = checkout_book(conn, member, copy, staff_id=_self_checkout_actor(conn))
        except CirculationError as exc:
            abort(409, str(exc))
    return render_template("member-self-checkout.html", book=book, receipt=result, copy=copy,
                           branches=(), selected=branch_id)


def _complete_online_payment(conn, payment_session, provider_session):
    if payment_session["status"] == "paid":
        return True
    if provider_session.get("payment_status") != "paid" or provider_session.get("status") not in (None, "complete"):
        return False
    if provider_session.get("amount_total") != payment_session["amount_cents"]:
        raise PaymentProviderError("The payment amount does not match the outstanding fine.")
    payment_intent = provider_session.get("payment_intent")
    provider_payment_id = payment_intent if isinstance(payment_intent, str) else str(provider_session.get("id", ""))
    system = conn.execute("SELECT user_id FROM users WHERE username = 'online-payments'").fetchone()
    if system is None:
        conn.execute("""
            INSERT OR IGNORE INTO users (username, email, password_hash, role, active)
            VALUES ('online-payments', 'online-payments@system.invalid', '!system-account', 'admin', 0)
        """)
        system = conn.execute("SELECT user_id FROM users WHERE username = 'online-payments'").fetchone()
    if system is None:
        raise PaymentProviderError("Online payment settlement is not initialized.")
    submission = f"stripe:{payment_session['provider_session_id']}"
    conn.execute("""
        INSERT OR IGNORE INTO fine_payments (borrow_id, staff_id, amount_cents, method, reference, submission)
        VALUES (?, ?, ?, 'card', ?, ?)
    """, (payment_session["borrow_id"], system["user_id"], payment_session["amount_cents"], provider_payment_id[:100], submission))
    conn.execute(
        "UPDATE online_payment_sessions SET status = 'paid', provider_payment_id = ?, updated_at = CURRENT_TIMESTAMP WHERE provider_session_id = ?",
        (provider_payment_id, payment_session["provider_session_id"]),
    )
    return True


@portal.post("/member/payments/<int:borrow_id>/checkout")
def online_payment(borrow_id):
    try:
        provider = StripeCheckoutProvider()
    except PaymentProviderError as exc:
        return render_template("portal-payment.html", error=str(exc)), 503
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        loan = conn.execute("""
            SELECT l.borrow_id, l.book_id, b.title, f.balance_cents
            FROM borrowing l LEFT JOIN books b USING (book_id) JOIN fine_balances f USING (borrow_id)
            WHERE l.borrow_id = ? AND l.member_id = ? AND f.balance_cents > 0
        """, (borrow_id, g.member["member_id"])).fetchone()
    if loan is None:
        abort(404)
    try:
        created = provider.create_checkout_session(
            loan["balance_cents"], f"Library fine - {loan['title'] or loan['book_id']}",
            url_for("portal.payment_return", provider_session_id="{CHECKOUT_SESSION_ID}", _external=True),
            url_for("portal.dashboard", _external=True), borrow_id,
        )
    except PaymentProviderError as exc:
        return render_template("portal-payment.html", error=str(exc)), 503
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        conn.execute("""
            INSERT INTO online_payment_sessions
                (provider_session_id, borrow_id, member_id, provider, currency, amount_cents)
            VALUES (?, ?, ?, 'stripe', ?, ?)
        """, (created["id"], borrow_id, g.member["member_id"], provider.currency, loan["balance_cents"]))
    return redirect(created["url"])


@portal.get("/member/payments/checkout/return/<provider_session_id>")
def payment_return(provider_session_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        payment_session = conn.execute(
            "SELECT * FROM online_payment_sessions WHERE provider_session_id = ? AND member_id = ?",
            (provider_session_id, g.member["member_id"]),
        ).fetchone()
    if payment_session is None:
        abort(404)
    try:
        provider_session = StripeCheckoutProvider().retrieve_checkout_session(provider_session_id)
        with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
            settled = _complete_online_payment(conn, payment_session, provider_session)
    except PaymentProviderError as exc:
        return render_template("portal-payment.html", error=str(exc)), 502
    if not settled:
        status = "expired" if provider_session.get("status") == "expired" else "failed"
        with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
            conn.execute(
                "UPDATE online_payment_sessions SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE provider_session_id = ? AND status = 'pending'",
                (status, provider_session_id),
            )
        return render_template("portal-payment.html", status=status,
                               error="Payment was not completed. Your fine remains outstanding."), 400
    return redirect(url_for("portal.dashboard"))


@portal.post("/payments/stripe/webhook")
def stripe_webhook():
    try:
        event = StripeCheckoutProvider.verify_webhook(request.get_data(), request.headers.get("Stripe-Signature", ""))
        if event.get("type") == "checkout.session.completed":
            provider_session = event.get("data", {}).get("object", {})
            provider_session_id = provider_session.get("id")
            with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
                payment_session = conn.execute(
                    "SELECT * FROM online_payment_sessions WHERE provider_session_id = ?", (provider_session_id,)
                ).fetchone()
                if payment_session:
                    _complete_online_payment(conn, payment_session, provider_session)
    except PaymentProviderError as exc:
        return str(exc), 400
    return "", 204


@portal.route("/member/profile", methods=("GET", "POST"))
def profile():
    editable_fields = ("name", "email", "phone", "institution_id", "class_name", "section", "department")
    values = g.member
    error = None
    verification_url = None
    message = None
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        deletion_request = conn.execute(
            "SELECT * FROM member_deletion_requests WHERE member_id = ? ORDER BY request_id DESC LIMIT 1",
            (g.member["member_id"],),
        ).fetchone()
    if request.method == "POST":
        values = {field: request.form.get(field, "").strip() for field in editable_fields}
        values.update({
            "member_type": g.member["member_type"],
            "expires_on": g.member["expires_on"],
        })
        email_changed = values["email"].lower() != (g.member["email"] or "").lower()
        token = None
        try:
            with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                save_member(conn, values, g.member["member_id"])
                if email_changed:
                    conn.execute("UPDATE members SET email_verified_at = NULL WHERE member_id = ?", (g.member["member_id"],))
                    if values["email"]:
                        token = create_member_email_token(conn, g.member["member_id"], values["email"].lower())
        except ValueError as exc:
            error = str(exc)
        else:
            if token:
                verification_url = url_for("portal.verify_email", token=token, _external=True) if current_app.testing else None
                if os.environ.get("LIBRARY_SMTP_HOST") and os.environ.get("LIBRARY_SMTP_FROM"):
                    send_email(
                        values["email"].lower(), "Verify your library email",
                        f"Verify your library email address here: {url_for('portal.verify_email', token=token, _external=True)}\nThis link expires in 24 hours.",
                    )
                message = "Your email was updated. Check your inbox to verify the new address."
            else:
                return redirect(url_for("portal.dashboard"))
    return render_template("member-profile.html", values=values, error=error, message=message,
                           verification_url=verification_url, email_verified_at=g.member["email_verified_at"],
                           deletion_request=deletion_request), 400 if error else 200


@portal.post("/member/account-deletion")
def request_account_deletion():
    if request.form.get("confirmation", "").strip().upper() != "DELETE MY ACCOUNT":
        abort(400, "Type DELETE MY ACCOUNT to confirm your request.")
    reason = request.form.get("reason", "").strip()
    if len(reason) > 500:
        abort(400, "Keep the deletion reason under 500 characters.")
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        conn.execute(
            """INSERT OR IGNORE INTO member_deletion_requests (member_id, reason)
               VALUES (?, ?)""",
            (g.member["member_id"], reason),
        )
    return redirect(url_for("portal.profile"))


@portal.route("/member/notifications", methods=("GET", "POST"))
def notification_preferences():
    if request.method == "POST":
        values = {field: int(field in request.form) for field in ("email_due_soon", "email_overdue", "email_hold_ready", "sms_enabled", "whatsapp_enabled")}
        with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
            conn.execute("""
                INSERT INTO member_notification_preferences
                    (member_id, email_due_soon, email_overdue, email_hold_ready, sms_enabled, whatsapp_enabled)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(member_id) DO UPDATE SET
                    email_due_soon = excluded.email_due_soon,
                    email_overdue = excluded.email_overdue,
                    email_hold_ready = excluded.email_hold_ready,
                    sms_enabled = excluded.sms_enabled,
                    whatsapp_enabled = excluded.whatsapp_enabled,
                    updated_at = CURRENT_TIMESTAMP
            """, (g.member["member_id"], values["email_due_soon"], values["email_overdue"], values["email_hold_ready"], values["sms_enabled"], values["whatsapp_enabled"]))
        return redirect(url_for("portal.notification_preferences"))
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        preferences = conn.execute(
            "SELECT email_due_soon, email_overdue, email_hold_ready, sms_enabled, whatsapp_enabled FROM member_notification_preferences WHERE member_id = ?",
            (g.member["member_id"],),
        ).fetchone()
    return render_template("portal-notification-preferences.html", preferences=preferences or {
        "email_due_soon": 1, "email_overdue": 1, "email_hold_ready": 1, "sms_enabled": 0, "whatsapp_enabled": 0,
    })


@portal.get("/member/inbox")
def member_inbox():
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        sync_member_notifications(conn, g.member["member_id"])
        notifications = conn.execute(
            """SELECT * FROM member_notifications
               WHERE member_id = ? ORDER BY read_at IS NULL DESC, created_at DESC, notification_id DESC""",
            (g.member["member_id"],),
        ).fetchall()
        unread_count = sum(1 for item in notifications if item["read_at"] is None)
    return render_template("member-inbox.html", notifications=notifications, unread_count=unread_count)


@portal.route("/member/preferences", methods=("GET", "POST"))
def member_preferences():
    error = None
    if request.method == "POST":
        locale = request.form.get("locale", "")
        if locale not in SUPPORTED_LOCALES:
            error = "Choose a supported language."
        else:
            with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
                conn.execute("UPDATE members SET locale = ? WHERE member_id = ?", (locale, g.member["member_id"]))
            return redirect(url_for("portal.member_preferences"))
    return render_template("member-preferences.html", locales=SUPPORTED_LOCALES,
                           selected_locale=g.locale, error=error), 400 if error else 200


@portal.post("/member/inbox/<int:notification_id>/read")
def mark_notification_read(notification_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        changed = conn.execute(
            "UPDATE member_notifications SET read_at = CURRENT_TIMESTAMP WHERE notification_id = ? AND member_id = ?",
            (notification_id, g.member["member_id"]),
        )
        if not changed.rowcount:
            abort(404)
    return redirect(url_for("portal.member_inbox"))


@portal.post("/member/inbox/read-all")
def mark_all_notifications_read():
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        conn.execute(
            "UPDATE member_notifications SET read_at = CURRENT_TIMESTAMP WHERE member_id = ? AND read_at IS NULL",
            (g.member["member_id"],),
        )
    return redirect(url_for("portal.member_inbox"))


@portal.get("/member/saved-searches")
def saved_searches():
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        searches = conn.execute(
            """SELECT s.*, br.name AS branch_name FROM member_saved_searches s
               LEFT JOIN branches br ON br.branch_id = s.branch_id
               WHERE s.member_id = ? ORDER BY s.created_at DESC, s.saved_search_id DESC""",
            (g.member["member_id"],),
        ).fetchall()
        favorites = conn.execute(
            """SELECT f.favorite_id, f.book_id, f.created_at, b.title, b.author, b.cover_url
               FROM member_favorites f JOIN books b USING (book_id)
               WHERE f.member_id = ? ORDER BY f.created_at DESC, f.favorite_id DESC""",
            (g.member["member_id"],),
        ).fetchall()
    return render_template("member-saved-searches.html", searches=searches, favorites=favorites)


@portal.post("/member/saved-searches")
def save_search():
    name = request.form.get("name", "").strip()[:80]
    availability = request.form.get("availability", "all")
    sort = request.form.get("sort", "title")
    if not 1 <= len(name) <= 80:
        abort(400, "Give the saved search a name of 1 to 80 characters.")
    if availability not in {"all", "available", "unavailable"} or sort not in {"title", "author", "availability"}:
        abort(400, "Choose a supported search filter.")
    branch_id = request.form.get("branch_id", type=int)
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        if branch_id is not None:
            try:
                branch_id = owning_branch(conn, branch_id)
            except ValueError as exc:
                abort(400, str(exc))
        conn.execute(
            """INSERT INTO member_saved_searches
               (member_id, name, query, author, subject, availability, sort, branch_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (g.member["member_id"], name, request.form.get("q", "").strip()[:160],
             request.form.get("author", "").strip()[:80], request.form.get("subject", "").strip()[:120],
             availability, sort, branch_id),
        )
    return redirect(url_for("portal.saved_searches"))


@portal.post("/member/saved-searches/<int:saved_search_id>/delete")
def delete_saved_search(saved_search_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        changed = conn.execute(
            "DELETE FROM member_saved_searches WHERE saved_search_id = ? AND member_id = ?",
            (saved_search_id, g.member["member_id"]),
        )
        if not changed.rowcount:
            abort(404)
    return redirect(url_for("portal.saved_searches"))


@portal.post("/member/favorites/<int:book_id>/toggle")
def toggle_favorite(book_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        if conn.execute("SELECT 1 FROM books WHERE book_id = ?", (book_id,)).fetchone() is None:
            abort(404)
        favorite = conn.execute(
            "SELECT favorite_id FROM member_favorites WHERE member_id = ? AND book_id = ?",
            (g.member["member_id"], book_id),
        ).fetchone()
        if favorite:
            conn.execute("DELETE FROM member_favorites WHERE favorite_id = ?", (favorite["favorite_id"],))
        else:
            conn.execute("INSERT INTO member_favorites (member_id, book_id) VALUES (?, ?)", (g.member["member_id"], book_id))
    return redirect(url_for("catalog.search"))


@portal.get("/member/verify-email/<token>")
def verify_email(token):
    if not 32 <= len(token) <= 128:
        return render_template("portal-email-verified.html", verified=False), 410
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        member_id = verify_member_email(conn, token)
    return render_template("portal-email-verified.html", verified=member_id is not None), 200 if member_id else 410


@portal.post("/member/loans/<int:borrow_id>/renew")
def renew(borrow_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        loan = conn.execute(
            "SELECT * FROM borrowing WHERE borrow_id = ? AND member_id = ?",
            (borrow_id, g.member["member_id"]),
        ).fetchone()
        if loan is None:
            abort(404)
        if conn.execute(
            "SELECT 1 FROM renewal_requests WHERE borrow_id = ? AND status = 'pending'", (borrow_id,)
        ).fetchone():
            abort(409, "A renewal request is already pending.")
        try:
            new_due = renewal_due_date(conn, loan)
        except ValueError as exc:
            abort(409, str(exc))
        conn.execute(
            """INSERT INTO renewal_requests (borrow_id, member_id, old_due_date, proposed_due_date)
               VALUES (?, ?, ?, ?)""",
            (borrow_id, g.member["member_id"], loan["due_date"], new_due),
        )
    return redirect(url_for("portal.dashboard"))


@portal.post("/member/password")
def password():
    current = request.form.get("current_password", "")
    new = request.form.get("new_password", "")
    if not 1 <= len(current) <= 256 or not 12 <= len(new) <= 256:
        abort(400, "Enter your current password and a new password of 12 to 256 characters.")
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        credentials = conn.execute("SELECT * FROM member_credentials WHERE member_id = ?", (g.member["member_id"],)).fetchone()
        if credentials is None or not check_password_hash(credentials["password_hash"], current):
            abort(400, "Current password is incorrect.")
        conn.execute("""
            UPDATE member_credentials SET password_hash = ?, session_version = session_version + 1
            WHERE member_id = ?
        """, (generate_password_hash(new), g.member["member_id"]))
    session.clear()
    return redirect(url_for("portal.sign_in"))


@portal.post("/member/sign-out")
def sign_out():
    if g.member and session.get("auth_session"):
        with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
            revoke_session(conn, session["auth_session"], "member", g.member["member_id"])
    session.clear()
    return redirect(url_for("portal.sign_in"))


@portal.get("/member/reservations")
def reservations():
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        refresh_waitlists(conn)
        rows = conn.execute("""
            SELECT r.*, b.title, br.name AS branch,
                   CASE WHEN r.status = 'waiting' THEN (
                       SELECT COUNT(*) FROM reservations ahead
                       WHERE ahead.book_id = r.book_id AND ahead.branch_id = r.branch_id
                         AND ahead.status = 'waiting' AND ahead.reservation_id <= r.reservation_id
                   ) ELSE NULL END AS queue_position
            FROM reservations r JOIN books b USING (book_id)
            JOIN branches br ON br.branch_id = r.branch_id WHERE r.member_id = ? ORDER BY r.reservation_id DESC
        """, (g.member["member_id"],)).fetchall()
        branch_rows = conn.execute("""
            SELECT DISTINCT c.book_id, br.branch_id, br.name FROM book_copies c
            JOIN branches br USING (branch_id) WHERE c.status <> 'withdrawn' ORDER BY br.name
        """).fetchall()
        policy = conn.execute(
            "SELECT loan_days FROM loan_policies WHERE member_type = ?", (g.member["member_type"],)
        ).fetchone()
        average_loan_days = max(1, int(policy["loan_days"] if policy else 14))
    branches_by_book = {}
    for row in branch_rows:
        branches_by_book.setdefault(row["book_id"], []).append(row)
    reservation_items = []
    for row in rows:
        item = dict(row)
        if item["status"] == "waiting" and item["queue_position"]:
            with closing(connect_db(current_app.config["DATABASE"])) as eta_conn:
                next_due = eta_conn.execute(
                    """SELECT MIN(l.due_date) AS due_date
                       FROM borrowing l LEFT JOIN book_copies c ON c.copy_id = l.copy_id
                       WHERE l.book_id = ? AND l.return_date IS NULL AND l.voided_at IS NULL
                         AND COALESCE(c.branch_id, l.checkout_branch_id) = ?""",
                    (item["book_id"], item["branch_id"]),
                ).fetchone()["due_date"]
            try:
                start = date.fromisoformat(str(next_due)[:10]) if next_due else date.today()
            except ValueError:
                start = date.today()
            item["eta_date"] = max(date.today(), start) + timedelta(
                days=max(1, item["queue_position"]) * average_loan_days
            )
        reservation_items.append(item)
    return render_template("member-reservations.html", reservations=reservation_items, branches_by_book=branches_by_book,
                           focus_id=request.args.get("focus", type=int))


@portal.get("/member/reservations/calendar.ics")
def reservation_calendar_feed():
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        refresh_waitlists(conn)
        query = """
            SELECT r.reservation_id, r.expires_at, b.title, c.accession, br.name AS branch
            FROM reservations r
            JOIN books b USING (book_id)
            JOIN branches br ON br.branch_id = r.branch_id
            LEFT JOIN book_copies c USING (copy_id)
            WHERE r.member_id = ? AND r.status = 'ready' AND r.expires_at > CURRENT_TIMESTAMP
        """
        params = [g.member["member_id"]]
        reservation_id = request.args.get("reservation_id", type=int)
        if reservation_id:
            query += " AND r.reservation_id = ?"
            params.append(reservation_id)
        query += " ORDER BY r.expires_at, r.reservation_id"
        rows = conn.execute(query, params).fetchall()
    return current_app.response_class(
        reservation_calendar(rows, "My library pickup reservations"),
        mimetype="text/calendar",
        headers={"Content-Disposition": "attachment; filename=library-reservations.ics"},
    )


@portal.get("/member/ebooks/<int:digital_id>")
def open_ebook(digital_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        edition = conn.execute("""
            SELECT d.digital_id, d.resource_url, d.format, b.title
            FROM digital_editions d JOIN books b USING (book_id)
            WHERE d.digital_id = ? AND d.active = 1
        """, (digital_id,)).fetchone()
        if edition is None:
            abort(404)
        conn.execute(
            """INSERT INTO ebook_access_events (digital_id, member_id, ip_address, user_agent)
               VALUES (?, ?, ?, ?)""",
            (digital_id, g.member["member_id"], request.remote_addr or "", request.user_agent.string[:500]),
        )
    return redirect(edition["resource_url"])


@portal.route("/member/reserve/<int:book_id>", methods=("GET", "POST"))
def reserve(book_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        if request.method == "POST":
            conn.execute("BEGIN IMMEDIATE")
        book = conn.execute("""
            SELECT b.book_id, b.title FROM books b WHERE b.book_id = ? AND EXISTS (
                SELECT 1 FROM book_copies c WHERE c.book_id = b.book_id AND c.status <> 'withdrawn'
            )
        """, (book_id,)).fetchone()
        if book is None:
            abort(404)
        if request.method == "GET":
            locations = conn.execute("""
                SELECT DISTINCT br.* FROM branches br JOIN book_copies c USING (branch_id)
                WHERE c.book_id = ? AND c.status <> 'withdrawn' ORDER BY br.branch_id
            """, (book_id,)).fetchall()
            return render_template("member-reserve.html", book=book, branches=locations,
                                   selected=request.args.get("branch_id", type=int))
        try:
            branch_id = owning_branch(conn, request.form.get("branch_id"))
        except ValueError as exc:
            abort(400, str(exc))
        if not conn.execute("""
            SELECT 1 FROM book_copies WHERE book_id = ? AND branch_id = ? AND status <> 'withdrawn'
        """, (book_id, branch_id)).fetchone():
            abort(409, "This title is not held by the selected branch.")

        member_id = g.member["member_id"]
        member = conn.execute("SELECT * FROM members WHERE member_id = ?", (member_id,)).fetchone()
        if message := eligibility_error(member):
            abort(409, message)
        if conn.execute("""
            SELECT 1 FROM borrowing WHERE book_id = ? AND member_id = ?
            AND return_date IS NULL AND voided_at IS NULL
        """, (book_id, member_id)).fetchone():
            abort(409, "You already have an open loan for this title.")
        refresh_title(conn, book_id)
        try:
            conn.execute(
                "INSERT INTO reservations (book_id, member_id, branch_id) VALUES (?, ?, ?)",
                (book_id, member_id, branch_id),
            )
        except sqlite3.IntegrityError:
            abort(409, "You already have a reservation for this title.")
        refresh_title(conn, book_id)
    return redirect(url_for("portal.reservations"))


@portal.post("/member/reservations/<int:reservation_id>/cancel")
def cancel_reservation(reservation_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        reservation = conn.execute(
            "SELECT * FROM reservations WHERE reservation_id = ? AND member_id = ?",
            (reservation_id, g.member["member_id"]),
        ).fetchone()
        if reservation is None:
            abort(404)
        if reservation["status"] not in ("waiting", "ready"):
            abort(409, "This reservation has already closed.")
        conn.execute("UPDATE reservations SET status = 'cancelled' WHERE reservation_id = ?", (reservation_id,))
        refresh_title(conn, reservation["book_id"])
    return redirect(url_for("portal.reservations"))


@portal.post("/member/reservations/<int:reservation_id>/branch")
def move_reservation(reservation_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        reservation = conn.execute(
            "SELECT * FROM reservations WHERE reservation_id = ? AND member_id = ?",
            (reservation_id, g.member["member_id"]),
        ).fetchone()
        if reservation is None:
            abort(404)
        if reservation["status"] != "waiting":
            abort(409, "Only a waiting reservation can change pickup branch.")
        try:
            branch_id = owning_branch(conn, request.form.get("branch_id"))
        except ValueError as exc:
            abort(400, str(exc))
        if not conn.execute(
            "SELECT 1 FROM book_copies WHERE book_id = ? AND branch_id = ? AND status <> 'withdrawn'",
            (reservation["book_id"], branch_id),
        ).fetchone():
            abort(409, "This title is not held by the selected branch.")
        conn.execute("UPDATE reservations SET branch_id = ? WHERE reservation_id = ?", (branch_id, reservation_id))
        refresh_title(conn, reservation["book_id"])
    return redirect(url_for("portal.reservations"))


@portal.get("/member/payments/<int:payment_id>")
def payment_receipt(payment_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        payment = receipt_record(conn, payment_id, g.member["member_id"])
    if payment is None:
        abort(404)
    return render_template("receipt.html", payment=payment)
