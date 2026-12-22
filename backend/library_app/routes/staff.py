import base64
import hashlib
import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from functools import wraps
from secrets import compare_digest, token_urlsafe

import click
from flask import Blueprint, abort, current_app, g, jsonify, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from ..database import connect_db, create_tables
from ..i18n import SUPPORTED_LOCALES, SUPPORTED_TIMEZONES, local_datetime, translate
from ..security import LoginRateLimiter
from ..security_mfa import new_secret, provisioning_uri, verify_totp
from ..services.api_keys import API_SCOPES, create_api_key
from ..services.dashboard import WIDGETS, ensure_dashboard_widgets
from ..services.mailer import send_email
from ..services.login_alerts import record_suspicious_login
from ..services.sessions import issue_session, revoke_session, session_hash, validate_session

staff = Blueprint("staff", __name__)
ROLES = ("admin", "librarian")
PERMISSIONS = ("circulation", "inventory", "finance", "reports")
DEFAULT_PERMISSIONS = {"admin": set(PERMISSIONS), "librarian": {"circulation", "inventory"}}
ADMIN_ENDPOINTS = {"remove_book"}
PUBLIC_ENDPOINTS = {"static", "core.health", "core.manifest", "core.service_worker", "core.offline", "catalog.search", "api_v1.catalog", "api_v1.books", "api_v1.members", "api_v1.history", "api_v1.stats", "portal.sign_in", "portal.verify_email", "portal.request_password_reset", "portal.complete_password_reset", "portal.stripe_webhook", "staff.login", "staff.sign_in", "staff.mfa_verify", "staff.accept_invitation", "staff.request_password_reset", "staff.complete_password_reset", "staff.passkey_auth_options", "staff.passkey_auth_verify", "integration.start", "integration.callback", "ops.livez", "ops.readyz", "ops.metrics", "ops.queuez", "ops.preflight", "docs.openapi_json", "docs.swagger_ui"}
CSRF_EXEMPT_ENDPOINTS = {"staff.sign_in", "staff.mfa_verify", "staff.accept_invitation", "staff.request_password_reset", "staff.complete_password_reset", "staff.passkey_auth_options", "staff.passkey_auth_verify", "portal.stripe_webhook"}


def staff_db():
    return connect_db(current_app.config["DATABASE"])


def _login_limiter():
    return current_app.extensions.setdefault("login_rate_limiter", LoginRateLimiter())


def _utc_now():
    return datetime.now(timezone.utc)


def _parse_utc(value):
    if not value:
        return None


def _token_hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _expires(hours=24):
    return (_utc_now() + timedelta(hours=hours)).isoformat()


def _send_account_email(recipient, subject, body):
    if not os.environ.get("LIBRARY_SMTP_HOST"):
        return False
    send_email(recipient, subject, body)
    return True
    try:
        return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = token_urlsafe(32)
    return session["csrf_token"]


def _base64url(value):
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


def _base64url_bytes(value):
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _webauthn_api():
    try:
        from webauthn import (
            base64url_to_bytes, generate_authentication_options, generate_registration_options,
            options_to_json, verify_authentication_response, verify_registration_response,
        )
        from webauthn.helpers.structs import UserVerificationRequirement
    except ImportError as exc:
        raise RuntimeError("Install the webauthn dependency to enable passkeys.") from exc
    return (base64url_to_bytes, generate_authentication_options, generate_registration_options,
            options_to_json, verify_authentication_response, verify_registration_response,
            UserVerificationRequirement)


@staff.before_app_request
def protect_staff_routes():
    if request.endpoint in (None, "static"):
        return

    issuer = current_app.config.get("INSTITUTION_ISSUER")
    link = session.get("oidc_link")
    if link and not issuer:
        session.clear()
        link = None

    g.staff = None
    if "staff_id" in session:
        with closing(staff_db()) as conn:
            g.staff = conn.execute(
                """SELECT user_id, username, email, role, locale, timezone FROM users
                   WHERE user_id = ? AND active = 1 AND session_version = ?
                   AND (? IS NULL OR EXISTS (SELECT 1 FROM institutional_identities i
                       WHERE i.identity_id = ? AND i.issuer = ? AND i.session_version = ? AND i.staff_id = users.user_id))""",
                (session["staff_id"], session["staff_version"], link, link, issuer, session.get("oidc_version")),
            ).fetchone()
        if g.staff is None:
            session.clear()
        elif session.get("auth_session"):
            with closing(staff_db()) as conn:
                if not validate_session(conn, session["auth_session"], "staff", g.staff["user_id"]):
                    g.staff = None
                    session.clear()

    g.locale = g.staff["locale"] if g.staff else current_app.config.get("DEFAULT_LOCALE", "en")
    g.timezone = g.staff["timezone"] if g.staff else current_app.config.get("DEFAULT_TIMEZONE", "UTC")

    g.member = None
    is_portal = request.blueprint == "portal"
    if is_portal and "member_id" in session:
        with closing(staff_db()) as conn:
            if link:
                g.member = conn.execute("""
                    SELECT m.* FROM members m JOIN institutional_identities i USING (member_id)
                    WHERE m.member_id = ? AND m.active = 1 AND i.identity_id = ? AND i.issuer = ? AND i.session_version = ?
                """, (session["member_id"], link, issuer, session.get("oidc_version"))).fetchone()
            else:
                g.member = conn.execute("""
                    SELECT m.* FROM members m JOIN member_credentials c USING (member_id)
                    WHERE m.member_id = ? AND m.active = 1 AND c.session_version = ?
                """, (session["member_id"], session["member_version"])).fetchone()
        if g.member is None:
            session.clear()
        else:
            g.locale = g.member["locale"]
            if session.get("auth_session"):
                with closing(staff_db()) as conn:
                    if not validate_session(conn, session["auth_session"], "member", g.member["member_id"]):
                        g.member = None
                        session.clear()

    if request.endpoint not in PUBLIC_ENDPOINTS and (g.member if is_portal else g.staff) is None:
        if request.method == "GET" and request.accept_mimetypes.best == "text/html":
            if request.endpoint == "portal.reserve":
                return redirect(url_for("portal.sign_in", reserve=request.view_args["book_id"],
                                        branch_id=request.args.get("branch_id", type=int)))
            return redirect(url_for("portal.sign_in" if is_portal else "staff.login"))
        return jsonify(error="Sign in to access this page."), 401

    if request.endpoint in ADMIN_ENDPOINTS and g.staff["role"] != "admin":
        return jsonify(error="Administrator access is required."), 403

    if request.method not in ("GET", "HEAD", "OPTIONS"):
        sent = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token", "")
        expected = session.get("csrf_token")
        if request.endpoint not in CSRF_EXEMPT_ENDPOINTS and (not expected or not compare_digest(sent.encode(), expected.encode())):
            return jsonify(error="Refresh the page and try again."), 400


def admin_required(view):
    @wraps(view)
    def checked(*args, **kwargs):
        if g.staff["role"] != "admin":
            abort(403)
        return view(*args, **kwargs)
    return checked


def has_permission(permission):
    if permission not in PERMISSIONS or not g.staff:
        return False
    if g.staff["role"] == "admin":
        return True
    with closing(staff_db()) as conn:
        row = conn.execute(
            "SELECT granted FROM staff_permissions WHERE staff_id = ? AND permission = ?",
            (g.staff["user_id"], permission),
        ).fetchone()
    return bool(row["granted"]) if row else permission in DEFAULT_PERMISSIONS[g.staff["role"]]


def permission_required(permission):
    def decorate(view):
        @wraps(view)
        def checked(*args, **kwargs):
            if not has_permission(permission):
                abort(403, f"The {permission} permission is required.")
            return view(*args, **kwargs)
        return checked
    return decorate


@staff.after_app_request
def protect_staff_responses(response):
    if request.endpoint != "static":
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
    return response


@staff.get("/")
def login():
    if g.staff:
        return redirect(url_for("core.index"))
    return render_template("login.html")


@staff.post("/loginuser")
def sign_in():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(message="Email and password are required."), 400
    email, password = data.get("email"), data.get("password")
    if not isinstance(email, str) or not isinstance(password, str) or len(password) > 256:
        return jsonify(message="Email and password are required."), 400
    source = request.remote_addr or "unknown"
    if not _login_limiter().allow(source):
        return jsonify(message="Too many sign-in attempts. Try again later."), 429, {"Retry-After": "60"}
    email = email.strip()
    with closing(staff_db()) as conn:
        user = conn.execute(
            """SELECT user_id, password_hash, session_version, failed_login_count, locked_until,
                      mfa_secret, mfa_enabled FROM users
               WHERE email = ? COLLATE NOCASE AND active = 1""",
            (email,),
        ).fetchone()
        locked_until = _parse_utc(user["locked_until"]) if user else None
        now = _utc_now()
        if locked_until and locked_until > now:
            retry_after = max(1, int((locked_until - now).total_seconds()))
            return jsonify(message="This account is temporarily locked."), 429, {"Retry-After": str(retry_after)}
        valid = user is not None and check_password_hash(user["password_hash"], password)
        if not valid:
            if user:
                failures = int(user["failed_login_count"] or 0) + 1
                new_lock = now + timedelta(minutes=15) if failures >= 5 else None
                conn.execute(
                    "UPDATE users SET failed_login_count = ?, locked_until = ? WHERE user_id = ?",
                    (failures, new_lock.isoformat() if new_lock else None, user["user_id"]),
                )
                conn.commit()
            return jsonify(message="Invalid email or password."), 401
        conn.execute(
            "UPDATE users SET failed_login_count = 0, locked_until = NULL, last_login_at = ? WHERE user_id = ?",
            (now.isoformat(), user["user_id"]),
        )
        conn.commit()
    _login_limiter().clear(source)
    if user is None:
        return jsonify(message="Invalid email or password."), 401
    session.clear()
    session.permanent = True
    if user["mfa_enabled"] and user["mfa_secret"]:
        session["pending_staff_id"] = user["user_id"]
        session["pending_staff_version"] = user["session_version"]
        return jsonify(message="MFA verification required.", mfa_required=True), 202
    session["staff_id"] = user["user_id"]
    session["staff_version"] = user["session_version"]
    with closing(staff_db()) as conn, conn:
        session["auth_session"] = issue_session(
            conn, "staff", user["user_id"], user["session_version"], request.user_agent.string, request.remote_addr
        )
        record_suspicious_login(
            conn, "staff", user["user_id"], request.user_agent.string, request.remote_addr, session["auth_session"]
        )
    csrf_token()
    return jsonify(message="Signed in.")


@staff.post("/staff/mfa/verify")
def mfa_verify():
    pending_id = session.get("pending_staff_id")
    if not pending_id:
        return jsonify(message="MFA sign-in has expired."), 401
    data = request.get_json(silent=True) or request.form
    code = data.get("code", "")
    with closing(staff_db()) as conn:
        user = conn.execute(
            """SELECT user_id, session_version, email, mfa_secret, mfa_enabled
               FROM users WHERE user_id = ? AND active = 1""", (pending_id,)
        ).fetchone()
    if not user or not user["mfa_enabled"] or not verify_totp(user["mfa_secret"], code):
        return jsonify(message="Invalid MFA code."), 401
    session.clear()
    session.permanent = True
    session["staff_id"] = user["user_id"]
    session["staff_version"] = user["session_version"]
    with closing(staff_db()) as conn, conn:
        session["auth_session"] = issue_session(
            conn, "staff", user["user_id"], user["session_version"], request.user_agent.string, request.remote_addr
        )
        record_suspicious_login(
            conn, "staff", user["user_id"], request.user_agent.string, request.remote_addr, session["auth_session"]
        )
    csrf_token()
    return jsonify(message="Signed in.")


@staff.route("/staff/mfa/setup", methods=("GET", "POST"))
def mfa_setup():
    if not g.staff:
        return jsonify(message="Sign in to configure MFA."), 401
    if request.method == "GET":
        secret = session.setdefault("mfa_setup_secret", new_secret())
        return jsonify(
            secret=secret,
            provisioning_uri=provisioning_uri(secret, g.staff["email"]),
            csrf_token=csrf_token(),
        )
    data = request.get_json(silent=True) or request.form
    secret = session.get("mfa_setup_secret")
    if not secret or not verify_totp(secret, data.get("code", "")):
        return jsonify(message="Enter the current six-digit code from your authenticator."), 400
    new_version = int(session.get("staff_version", 0)) + 1
    with closing(staff_db()) as conn, conn:
        conn.execute(
            "UPDATE users SET mfa_secret = ?, mfa_enabled = 1, session_version = session_version + 1 WHERE user_id = ?",
            (secret, g.staff["user_id"]),
        )
        if session.get("auth_session"):
            conn.execute(
                """UPDATE auth_sessions SET session_version = ?
                   WHERE session_hash = ? AND principal_type = 'staff' AND staff_id = ?""",
                (new_version, session_hash(session["auth_session"]), g.staff["user_id"]),
            )
    session.pop("mfa_setup_secret", None)
    session["staff_version"] = new_version
    return jsonify(message="MFA enabled for this account.")


@staff.get("/staff/mfa")
def mfa_management():
    with closing(staff_db()) as conn:
        account = conn.execute(
            "SELECT mfa_enabled FROM users WHERE user_id = ?",
            (g.staff["user_id"],),
        ).fetchone()
    return render_template("staff-mfa.html", mfa_enabled=bool(account and account["mfa_enabled"]))


@staff.post("/staff/mfa/disable")
def mfa_disable():
    data = request.get_json(silent=True) or request.form
    password = data.get("password", "")
    if not isinstance(password, str) or not password:
        return jsonify(message="Enter your current staff password to disable MFA."), 400
    new_version = int(session.get("staff_version", 0)) + 1
    with closing(staff_db()) as conn, conn:
        account = conn.execute(
            "SELECT password_hash, mfa_enabled FROM users WHERE user_id = ? AND active = 1",
            (g.staff["user_id"],),
        ).fetchone()
        if not account or not check_password_hash(account["password_hash"], password):
            return jsonify(message="The current staff password is incorrect."), 400
        if not account["mfa_enabled"]:
            return jsonify(message="MFA is already disabled.")
        conn.execute(
            "UPDATE users SET mfa_secret = NULL, mfa_enabled = 0, session_version = session_version + 1 WHERE user_id = ?",
            (g.staff["user_id"],),
        )
        if session.get("auth_session"):
            conn.execute(
                """UPDATE auth_sessions SET session_version = ?
                   WHERE session_hash = ? AND principal_type = 'staff' AND staff_id = ?""",
                (new_version, session_hash(session["auth_session"]), g.staff["user_id"]),
            )
    session["staff_version"] = new_version
    return jsonify(message="MFA disabled for this account.")


@staff.post("/staff/<int:staff_id>/permissions")
@admin_required
def update_permissions(staff_id):
    data = request.get_json(silent=True)
    requested = data.get("permissions", []) if isinstance(data, dict) else request.form.getlist("permissions")
    if isinstance(requested, str):
        requested = [requested]
    permissions = set(requested or [])
    if not permissions.issubset(PERMISSIONS):
        return jsonify(message="Choose only valid staff permissions."), 400
    with closing(staff_db()) as conn, conn:
        if conn.execute("SELECT 1 FROM users WHERE user_id = ?", (staff_id,)).fetchone() is None:
            return jsonify(message="Staff account not found."), 404
        conn.execute("UPDATE users SET permission_template_id = NULL WHERE user_id = ?", (staff_id,))
        conn.execute("DELETE FROM staff_permissions WHERE staff_id = ?", (staff_id,))
        conn.executemany(
            "INSERT INTO staff_permissions (staff_id, permission, granted) VALUES (?, ?, 1)",
            ((staff_id, permission) for permission in sorted(permissions)),
        )
    if request.is_json:
        return jsonify(message="Staff permissions updated.", permissions=sorted(permissions))
    return redirect(url_for("staff.permission_screen"))


@staff.get("/staff/permissions")
@admin_required
def permission_screen():
    with closing(staff_db()) as conn:
        accounts = conn.execute(
            "SELECT user_id, username, email, role, active, permission_template_id FROM users ORDER BY username"
        ).fetchall()
        permission_rows = conn.execute(
            "SELECT staff_id, permission FROM staff_permissions WHERE granted = 1 ORDER BY staff_id, permission"
        ).fetchall()
        branch_rows = conn.execute("SELECT branch_id, code, name FROM branches ORDER BY name").fetchall()
        branch_access_rows = conn.execute(
            "SELECT staff_id, branch_id, can_view, can_edit FROM staff_branch_access ORDER BY staff_id, branch_id"
        ).fetchall()
        templates = conn.execute(
            "SELECT * FROM permission_templates ORDER BY name"
        ).fetchall()
        template_rows = conn.execute(
            "SELECT template_id, permission FROM permission_template_grants ORDER BY template_id, permission"
        ).fetchall()
    grants = {account["user_id"]: set() for account in accounts}
    for row in permission_rows:
        grants.setdefault(row["staff_id"], set()).add(row["permission"])
    branch_access = {}
    for row in branch_access_rows:
        branch_access.setdefault(row["staff_id"], {})[row["branch_id"]] = row
    template_grants = {}
    for row in template_rows:
        template_grants.setdefault(row["template_id"], set()).add(row["permission"])
    return render_template(
        "permissions.html", accounts=accounts, permissions=PERMISSIONS,
        grants=grants, branches=branch_rows, branch_access=branch_access,
        defaults=DEFAULT_PERMISSIONS, templates=templates, template_grants=template_grants,
    )


@staff.post("/staff/permission-templates")
@admin_required
def create_permission_template():
    from .audit import staff_event

    name = request.form.get("name", "").strip()
    description = request.form.get("description", "").strip()
    requested = set(request.form.getlist("permissions"))
    if not 2 <= len(name) <= 80 or len(description) > 240 or not requested.issubset(PERMISSIONS) or not requested:
        abort(400, "Enter a template name, description, and at least one valid permission.")
    try:
        with closing(staff_db()) as conn, conn:
            template_id = conn.execute(
                "INSERT INTO permission_templates (name, description, created_by) VALUES (?, ?, ?)",
                (name, description, g.staff["user_id"]),
            ).lastrowid
            conn.executemany(
                "INSERT INTO permission_template_grants (template_id, permission) VALUES (?, ?)",
                ((template_id, permission) for permission in sorted(requested)),
            )
            staff_event(conn, "Permission template created", "permission_template", template_id, name)
    except sqlite3.IntegrityError:
        abort(409, "A permission template with that name already exists.")
    return redirect(url_for("staff.permission_screen"))


@staff.post("/staff/<int:staff_id>/apply-permission-template")
@admin_required
def apply_permission_template(staff_id):
    from .audit import staff_event

    template_id = request.form.get("template_id", type=int)
    with closing(staff_db()) as conn, conn:
        template = conn.execute(
            "SELECT * FROM permission_templates WHERE template_id = ?", (template_id,)
        ).fetchone()
        if template is None or conn.execute("SELECT 1 FROM users WHERE user_id = ?", (staff_id,)).fetchone() is None:
            abort(404)
        permissions = [row["permission"] for row in conn.execute(
            "SELECT permission FROM permission_template_grants WHERE template_id = ? ORDER BY permission",
            (template_id,),
        ).fetchall()]
        conn.execute("DELETE FROM staff_permissions WHERE staff_id = ?", (staff_id,))
        conn.executemany(
            "INSERT INTO staff_permissions (staff_id, permission, granted) VALUES (?, ?, 1)",
            ((staff_id, permission) for permission in permissions),
        )
        conn.execute("UPDATE users SET permission_template_id = ? WHERE user_id = ?", (template_id, staff_id))
        staff_event(conn, "Permission template applied", "staff", staff_id, template["name"])
    return redirect(url_for("staff.permission_screen"))


@staff.post("/staff/<int:staff_id>/branch-access")
@admin_required
def update_branch_access(staff_id):
    views = {int(value) for value in request.form.getlist("branch_view") if str(value).isdigit()}
    edits = {int(value) for value in request.form.getlist("branch_edit") if str(value).isdigit()}
    if not edits.issubset(views):
        abort(400, "A branch must be viewable before it can be editable.")
    with closing(staff_db()) as conn, conn:
        if conn.execute("SELECT 1 FROM users WHERE user_id = ?", (staff_id,)).fetchone() is None:
            abort(404)
        branch_ids = {row["branch_id"] for row in conn.execute("SELECT branch_id FROM branches").fetchall()}
        if not views.issubset(branch_ids):
            abort(400, "Choose only registered branches.")
        conn.execute("DELETE FROM staff_branch_access WHERE staff_id = ?", (staff_id,))
        conn.executemany(
            "INSERT INTO staff_branch_access (staff_id, branch_id, can_view, can_edit) VALUES (?, ?, 1, ?)",
            ((staff_id, branch_id, 1 if branch_id in edits else 0) for branch_id in sorted(views)),
        )
    return redirect(url_for("staff.permission_screen"))


@staff.post("/staff/invitations")
@admin_required
def create_invitation():
    data = request.get_json(silent=True) or request.form
    name = str(data.get("name", "")).strip()
    email = str(data.get("email", "")).strip().lower()
    role = str(data.get("role", "librarian"))
    if not 1 <= len(name) <= 80 or not 3 <= len(email) <= 254 or "@" not in email or role not in ROLES:
        return jsonify(message="Enter a valid name, email, and staff role."), 400
    token = token_urlsafe(32)
    with closing(staff_db()) as conn, conn:
        conn.execute(
            """INSERT INTO staff_invitations (token_hash, name, email, role, expires_at)
               VALUES (?, ?, ?, ?, ?)""",
            (_token_hash(token), name, email, role, _expires()),
        )
    link = url_for("staff.accept_invitation", token=token, _external=True)
    delivered = _send_account_email(
        email, "Library staff invitation",
        f"You have been invited as a {role}. Complete setup here: {link}\nThis link expires in 24 hours.",
    )
    payload = {"message": "Invitation created.", "delivery": "email" if delivered else "manual"}
    if not delivered:
        payload["invite_url"] = link
    return jsonify(**payload), 201


@staff.route("/staff/invitations/<token>", methods=("GET", "POST"))
def accept_invitation(token):
    with closing(staff_db()) as conn:
        invitation = conn.execute(
            """SELECT * FROM staff_invitations
               WHERE token_hash = ? AND used_at IS NULL AND expires_at > CURRENT_TIMESTAMP""",
            (_token_hash(token),),
        ).fetchone()
    if invitation is None:
        return jsonify(message="This invitation is invalid or expired."), 410
    if request.method == "GET":
        return jsonify(name=invitation["name"], email=invitation["email"], role=invitation["role"])
    data = request.get_json(silent=True) or request.form
    password = data.get("password", "")
    if not isinstance(password, str) or not 12 <= len(password) <= 256:
        return jsonify(message="Choose a password of 12 to 256 characters."), 400
    try:
        with closing(staff_db()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            save_staff(conn, invitation["name"], invitation["email"], invitation["role"], password)
            conn.execute("UPDATE staff_invitations SET used_at = CURRENT_TIMESTAMP WHERE token_hash = ?", (_token_hash(token),))
    except (ValueError, sqlite3.IntegrityError) as exc:
        return jsonify(message=str(exc) or "That email is already registered."), 409
    return jsonify(message="Staff account activated. You can now sign in.")


@staff.post("/staff/password-reset")
def request_password_reset():
    data = request.get_json(silent=True) or request.form
    email = str(data.get("email", "")).strip().lower()
    token = token_urlsafe(32)
    with closing(staff_db()) as conn, conn:
        user = conn.execute("SELECT user_id FROM users WHERE email = ? COLLATE NOCASE AND active = 1", (email,)).fetchone()
        if user:
            conn.execute(
                "INSERT INTO staff_password_resets (token_hash, staff_id, expires_at) VALUES (?, ?, ?)",
                (_token_hash(token), user["user_id"], _expires(1)),
            )
    if user:
        link = url_for("staff.complete_password_reset", token=token, _external=True)
        _send_account_email(email, "Library staff password reset", f"Reset your password here: {link}\nThis link expires in one hour.")
    response = {"message": "If that account exists, password reset instructions have been sent."}
    if user and current_app.testing:
        response["reset_url"] = url_for("staff.complete_password_reset", token=token, _external=True)
    return jsonify(**response)


@staff.post("/staff/password-reset/<token>")
def complete_password_reset(token):
    data = request.get_json(silent=True) or request.form
    password = data.get("password", "")
    if not isinstance(password, str) or not 12 <= len(password) <= 256:
        return jsonify(message="Choose a password of 12 to 256 characters."), 400
    with closing(staff_db()) as conn, conn:
        reset = conn.execute(
            """SELECT * FROM staff_password_resets
               WHERE token_hash = ? AND used_at IS NULL AND expires_at > CURRENT_TIMESTAMP""",
            (_token_hash(token),),
        ).fetchone()
        if reset is None:
            return jsonify(message="This password reset link is invalid or expired."), 410
        conn.execute(
            """UPDATE users SET password_hash = ?, session_version = session_version + 1,
                      failed_login_count = 0, locked_until = NULL WHERE user_id = ?""",
            (generate_password_hash(password), reset["staff_id"]),
        )
        conn.execute("UPDATE staff_password_resets SET used_at = CURRENT_TIMESTAMP WHERE token_hash = ?", (_token_hash(token),))
    return jsonify(message="Password reset complete. All previous sessions were revoked.")


@staff.post("/staff/<int:staff_id>/revoke-sessions")
@admin_required
def revoke_sessions(staff_id):
    with closing(staff_db()) as conn, conn:
        changed = conn.execute("UPDATE users SET session_version = session_version + 1 WHERE user_id = ?", (staff_id,))
    if not changed.rowcount:
        return jsonify(message="Staff account not found."), 404
    return jsonify(message="All sessions for this staff account were revoked.")


@staff.get("/staff/sessions")
def sessions():
    with closing(staff_db()) as conn:
        records = conn.execute(
            """SELECT session_hash, user_agent, ip_address, created_at, last_seen_at, revoked_at
               FROM auth_sessions WHERE principal_type = 'staff' AND staff_id = ?
               ORDER BY revoked_at IS NULL DESC, last_seen_at DESC""",
            (g.staff["user_id"],),
        ).fetchall()
    return render_template("staff-sessions.html", sessions=records,
                           current_hash=session_hash(session.get("auth_session", "")))


@staff.post("/staff/sessions/<session_id>/revoke")
def revoke_own_session(session_id):
    with closing(staff_db()) as conn, conn:
        revoke_session(conn, session_id, "staff", g.staff["user_id"])
    if session_hash(session.get("auth_session", "")) == session_id:
        session.clear()
        return redirect(url_for("staff.login"))
    return redirect(url_for("staff.sessions"))


@staff.post("/staff/sessions/revoke-others")
def revoke_other_sessions():
    current = session_hash(session.get("auth_session", ""))
    with closing(staff_db()) as conn, conn:
        conn.execute(
            "UPDATE auth_sessions SET revoked_at = CURRENT_TIMESTAMP WHERE principal_type = 'staff' AND staff_id = ? AND session_hash <> ? AND revoked_at IS NULL",
            (g.staff["user_id"], current),
        )
    return redirect(url_for("staff.sessions"))


@staff.route("/staff/api-keys", methods=("GET", "POST"))
def api_keys():
    created_key = None
    error = None
    if request.method == "POST":
        try:
            with closing(staff_db()) as conn, conn:
                created_key, _ = create_api_key(
                    conn, g.staff["user_id"], request.form.get("name", ""),
                    request.form.getlist("scopes"), request.form.get("expires_days", 0),
                )
        except ValueError as exc:
            error = str(exc)
    with closing(staff_db()) as conn:
        records = conn.execute(
            """SELECT api_key_id, name, key_prefix, scopes, created_at, last_used_at, expires_at, revoked_at
               FROM api_keys WHERE staff_id = ? ORDER BY revoked_at IS NULL DESC, created_at DESC""",
            (g.staff["user_id"],),
        ).fetchall()
    return render_template("staff-api-keys.html", api_keys=records, api_scopes=API_SCOPES,
                           created_key=created_key, error=error, now_iso=_utc_now().isoformat())


@staff.post("/staff/api-keys/<int:api_key_id>/revoke")
def revoke_api_key(api_key_id):
    with closing(staff_db()) as conn, conn:
        changed = conn.execute(
            "UPDATE api_keys SET revoked_at = CURRENT_TIMESTAMP WHERE api_key_id = ? AND staff_id = ? AND revoked_at IS NULL",
            (api_key_id, g.staff["user_id"]),
        )
        if not changed.rowcount:
            abort(404)
    return redirect(url_for("staff.api_keys"))


@staff.route("/staff/dashboard-widgets", methods=("GET", "POST"))
def dashboard_widgets():
    with closing(staff_db()) as conn, conn:
        rows = ensure_dashboard_widgets(conn, g.staff["user_id"])
        if request.method == "POST":
            visible = set(request.form.getlist("visible"))
            for fallback_position, (key, _, _) in enumerate(WIDGETS):
                try:
                    position = max(0, min(99, int(request.form.get(f"position_{key}", fallback_position))))
                except (TypeError, ValueError):
                    position = fallback_position
                conn.execute(
                    """UPDATE staff_dashboard_widgets SET position = ?, visible = ?
                       WHERE staff_id = ? AND widget_key = ?""",
                    (position, int(key in visible), g.staff["user_id"], key),
                )
            return redirect(url_for("staff.dashboard_widgets"))
        rows = ensure_dashboard_widgets(conn, g.staff["user_id"])
    return render_template("staff-dashboard-widgets.html", widgets=WIDGETS, settings={row["widget_key"]: row for row in rows})


@staff.get("/staff/login-alerts")
def login_alerts():
    with closing(staff_db()) as conn:
        alerts = conn.execute(
            """SELECT alert_id, ip_address, user_agent, reason, created_at, acknowledged_at
               FROM suspicious_login_alerts
               WHERE principal_type = 'staff' AND staff_id = ?
               ORDER BY acknowledged_at IS NULL DESC, created_at DESC, alert_id DESC""",
            (g.staff["user_id"],),
        ).fetchall()
    return render_template("staff-login-alerts.html", alerts=alerts)


@staff.post("/staff/login-alerts/<int:alert_id>/acknowledge")
def acknowledge_login_alert(alert_id):
    with closing(staff_db()) as conn, conn:
        changed = conn.execute(
            """UPDATE suspicious_login_alerts
               SET acknowledged_at = CURRENT_TIMESTAMP, acknowledged_by = ?
               WHERE alert_id = ? AND principal_type = 'staff' AND staff_id = ?""",
            (f"staff:{g.staff['user_id']}", alert_id, g.staff["user_id"]),
        )
        if not changed.rowcount:
            abort(404)
    return redirect(url_for("staff.login_alerts"))


@staff.post("/logout")
def sign_out():
    if g.staff and session.get("auth_session"):
        with closing(staff_db()) as conn, conn:
            revoke_session(conn, session["auth_session"], "staff", g.staff["user_id"])
    session.clear()
    return redirect(url_for("staff.login"))


def save_staff(conn, name, email, role, password, reset=False):
    email = email.strip().lower()
    name = name.strip()
    if not 1 <= len(name) <= 80 or not 3 <= len(email) <= 254 or "@" not in email:
        raise ValueError("Enter a staff name and a valid email address.")
    if not 12 <= len(password) <= 256 or role not in ROLES:
        raise ValueError("Choose a staff role and a password of 12 to 256 characters.")

    password_hash = generate_password_hash(password)
    matches = conn.execute(
        "SELECT user_id FROM users WHERE email = ? COLLATE NOCASE", (email,)
    ).fetchall()
    if len(matches) > 1 or (matches and not reset):
        raise ValueError("A staff account already uses that email address.")
    if matches:
        conn.execute(
            """UPDATE users SET username = ?, email = ?, role = ?, password_hash = ?,
               active = 1, session_version = session_version + 1 WHERE user_id = ?""",
            (name, email, role, password_hash, matches[0]["user_id"]),
        )
    else:
        conn.execute(
            "INSERT INTO users (username, email, role, password_hash, active) VALUES (?, ?, ?, ?, 1)",
            (name, email, role, password_hash),
        )


@staff.route("/staff", methods=("GET", "POST"))
@admin_required
def accounts():
    error = None
    with closing(staff_db()) as conn:
        if request.method == "POST":
            try:
                with conn:
                    conn.execute("BEGIN IMMEDIATE")
                    save_staff(
                        conn, request.form.get("name", ""), request.form.get("email", ""),
                        request.form.get("role", ""), request.form.get("password", ""),
                    )
            except ValueError as exc:
                error = str(exc)
            except sqlite3.IntegrityError:
                error = "A staff account already uses that name."
            else:
                return redirect(url_for("staff.accounts"))
        users = conn.execute("SELECT username, email, role, active FROM users ORDER BY username").fetchall()
    return render_template("staff.html", accounts=users, error=error), 400 if error else 200


@staff.route("/staff/preferences", methods=("GET", "POST"))
def preferences():
    error = None
    if request.method == "POST":
        locale = request.form.get("locale", "")
        timezone_name = request.form.get("timezone", "")
        if locale not in SUPPORTED_LOCALES:
            error = "Choose a supported language."
        elif timezone_name not in SUPPORTED_TIMEZONES:
            error = "Choose a supported timezone."
        else:
            with closing(staff_db()) as conn, conn:
                conn.execute(
                    "UPDATE users SET locale = ?, timezone = ? WHERE user_id = ?",
                    (locale, timezone_name, g.staff["user_id"]),
                )
            return redirect(url_for("staff.preferences"))
    return render_template(
        "staff-preferences.html", locales=SUPPORTED_LOCALES, timezones=SUPPORTED_TIMEZONES,
        selected_locale=g.staff["locale"], selected_timezone=g.staff["timezone"], error=error,
    ), 400 if error else 200


@staff.get("/staff/passkeys")
def passkeys():
    with closing(staff_db()) as conn:
        credentials = conn.execute(
            "SELECT credential_id, device_type, backed_up, created_at, last_used_at FROM passkey_credentials WHERE staff_id = ? ORDER BY created_at DESC",
            (g.staff["user_id"],),
        ).fetchall()
    return render_template("passkeys.html", credentials=credentials)


@staff.get("/staff/passkeys/options")
def passkey_registration_options():
    try:
        _, _, generate_registration_options, options_to_json, _, _, verification = _webauthn_api()
        options = generate_registration_options(
            rp_id=current_app.config["WEBAUTHN_RP_ID"], rp_name="Library Management System",
            user_id=str(g.staff["user_id"]).encode(), user_name=g.staff["email"],
            user_display_name=g.staff["username"], user_verification=verification.REQUIRED,
        )
    except RuntimeError as exc:
        return jsonify(error=str(exc)), 503
    session["passkey_registration_challenge"] = _base64url(options.challenge)
    return current_app.response_class(options_to_json(options), mimetype="application/json")


@staff.post("/staff/passkeys/register")
def register_passkey():
    payload = request.get_json(silent=True)
    challenge = session.pop("passkey_registration_challenge", None)
    if not isinstance(payload, dict) or not challenge:
        return jsonify(error="Start passkey registration again."), 400
    try:
        _, _, _, _, _, verify_registration_response, _ = _webauthn_api()
        verification = verify_registration_response(
            credential=payload, expected_challenge=_base64url_bytes(challenge),
            expected_rp_id=current_app.config["WEBAUTHN_RP_ID"], expected_origin=current_app.config["WEBAUTHN_ORIGIN"],
            require_user_verification=True,
        )
    except Exception:
        return jsonify(error="Passkey registration could not be verified."), 400
    response = payload.get("response", {})
    with closing(staff_db()) as conn, conn:
        conn.execute(
            """INSERT INTO passkey_credentials
               (credential_id, staff_id, public_key, sign_count, device_type, backed_up, transports)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (verification.credential_id, g.staff["user_id"], verification.credential_public_key,
             verification.sign_count, str(verification.credential_device_type or ""),
             int(bool(verification.credential_backed_up)), json.dumps(response.get("transports", []))),
        )
    return jsonify(message="Passkey registered.")


@staff.delete("/staff/passkeys/<credential_id>")
def remove_passkey(credential_id):
    try:
        raw_id = _base64url_bytes(credential_id)
    except (ValueError, base64.binascii.Error):
        abort(400)
    with closing(staff_db()) as conn, conn:
        changed = conn.execute("DELETE FROM passkey_credentials WHERE credential_id = ? AND staff_id = ?", (raw_id, g.staff["user_id"]))
    if not changed.rowcount:
        abort(404)
    return jsonify(message="Passkey removed.")


@staff.post("/passkey/options")
def passkey_auth_options():
    try:
        _, generate_authentication_options, _, options_to_json, _, _, verification = _webauthn_api()
        options = generate_authentication_options(
            rp_id=current_app.config["WEBAUTHN_RP_ID"], user_verification=verification.REQUIRED,
        )
    except RuntimeError as exc:
        return jsonify(error=str(exc)), 503
    session["passkey_auth_challenge"] = _base64url(options.challenge)
    return current_app.response_class(options_to_json(options), mimetype="application/json")


@staff.post("/passkey/verify")
def passkey_auth_verify():
    payload = request.get_json(silent=True)
    challenge = session.pop("passkey_auth_challenge", None)
    if not isinstance(payload, dict) or not challenge:
        return jsonify(error="Start passkey sign-in again."), 400
    try:
        _, _, _, _, verify_authentication_response, _, _ = _webauthn_api()
        raw_id = _base64url_bytes(payload.get("rawId") or payload.get("id", ""))
    except (ValueError, base64.binascii.Error, RuntimeError):
        return jsonify(error="Invalid passkey credential."), 400
    with closing(staff_db()) as conn:
        stored = conn.execute("SELECT * FROM passkey_credentials WHERE credential_id = ?", (raw_id,)).fetchone()
    if stored is None:
        return jsonify(error="Passkey is not registered."), 401
    try:
        verification = verify_authentication_response(
            credential=payload, expected_challenge=_base64url_bytes(challenge),
            expected_rp_id=current_app.config["WEBAUTHN_RP_ID"], expected_origin=current_app.config["WEBAUTHN_ORIGIN"],
            credential_public_key=stored["public_key"], credential_current_sign_count=stored["sign_count"],
            require_user_verification=True,
        )
    except Exception:
        return jsonify(error="Passkey sign-in could not be verified."), 401
    with closing(staff_db()) as conn, conn:
        user = conn.execute("SELECT user_id, session_version FROM users WHERE user_id = ? AND active = 1", (stored["staff_id"],)).fetchone()
        if user is None:
            return jsonify(error="This staff account is inactive."), 403
        conn.execute("UPDATE passkey_credentials SET sign_count = ?, last_used_at = CURRENT_TIMESTAMP WHERE credential_id = ?", (verification.new_sign_count, raw_id))
    session.clear()
    session.permanent = True
    session["staff_id"] = user["user_id"]
    session["staff_version"] = user["session_version"]
    with closing(staff_db()) as conn, conn:
        session["auth_session"] = issue_session(
            conn, "staff", user["user_id"], user["session_version"], request.user_agent.string, request.remote_addr
        )
        record_suspicious_login(
            conn, "staff", user["user_id"], request.user_agent.string, request.remote_addr, session["auth_session"]
        )
    csrf_token()
    return jsonify(message="Signed in.")


def register_staff(app):
    app.register_blueprint(staff)
    app.jinja_env.globals["csrf_token"] = csrf_token
    app.jinja_env.globals["t"] = lambda text: translate(text, getattr(g, "locale", "en"))
    app.jinja_env.filters["local_datetime"] = lambda value: local_datetime(value, getattr(g, "timezone", "UTC"))

    @app.cli.command("init-db")
    def init_db():
        """Create or upgrade the library database."""
        create_tables(app.config["DATABASE"])
        click.echo("Database initialized.")

    @app.cli.command("create-staff")
    @click.option("--name", prompt=True)
    @click.option("--email", prompt=True)
    @click.option("--role", type=click.Choice(ROLES), default="admin", show_default=True)
    @click.option("--reset", is_flag=True, help="Reset and activate the existing account at this email.")
    @click.password_option(confirmation_prompt=True)
    def create_staff(name, email, role, reset, password):
        """Provision a staff account. Passwords are entered at the prompt."""
        create_tables(app.config["DATABASE"])
        try:
            with closing(staff_db()) as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                save_staff(conn, name, email, role, password, reset)
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc
        except sqlite3.IntegrityError as exc:
            raise click.ClickException("A staff account already uses that name.") from exc
        click.echo("Staff account saved.")
