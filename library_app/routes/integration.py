import csv
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

import click
from defusedxml.common import DefusedXmlException
from openpyxl.utils.exceptions import InvalidFileException
from flask import Blueprint, abort, current_app, redirect, render_template, request, session, url_for
from werkzeug.datastructures import FileStorage

from .audit import staff_event
from ..database import connect_db
from .imports import read_upload
from .members import save_member
from .staff import admin_required

integration = Blueprint("integration", __name__)
REQUIRED_ROSTER = {"roster": ("institution_id", "name", "member_type")}
OPTIONAL_ROSTER = {"roster": ("email", "class_name", "section", "department", "expires_on", "active")}
ROSTER_ERRORS = (ValueError, csv.Error, BadZipFile, InvalidFileException, ParseError,
                 DefusedXmlException, sqlite3.IntegrityError, OSError, KeyError)
OIDC_ENV = ("ISSUER", "CLIENT_ID", "CLIENT_SECRET", "CALLBACK")


def roster_rows(upload):
    return read_upload(upload, "roster", REQUIRED_ROSTER, OPTIONAL_ROSTER)


def sync_roster(conn, rows, apply, staff_id=None):
    seen = set()
    created = updated = 0
    conn.execute("BEGIN IMMEDIATE")
    for number, profile in rows:
        institution_id = profile["institution_id"]
        kind = profile["member_type"].lower()
        active = profile.get("active", "").strip()
        if not institution_id or institution_id.casefold() in seen or kind not in ("student", "staff") or active not in ("", "0", "1"):
            raise ValueError(f"Row {number}: enter a unique institution ID, student or staff type, and optional active flag of 0 or 1.")
        seen.add(institution_id.casefold())
        existing = conn.execute(
            "SELECT * FROM members WHERE institution_id = ?", (institution_id,)
        ).fetchone()
        member_id = existing["member_id"] if existing else None
        fields = {**(dict(existing) if existing else {}), **profile, "member_type": kind}
        try:
            target = save_member(conn, fields, member_id)
        except ValueError as exc:
            raise ValueError(f"Row {number}: {exc}") from exc
        if active:
            conn.execute("UPDATE members SET active = ? WHERE member_id = ?", (active, target))
            if active == "0" and existing and existing["active"]:
                conn.execute("UPDATE member_credentials SET session_version = session_version + 1 WHERE member_id = ?", (target,))
                conn.execute("UPDATE institutional_identities SET session_version = session_version + 1 WHERE member_id = ?", (target,))
        if existing:
            updated += 1
        else:
            created += 1
    if apply:
        staff_event(conn, "Roster synchronized", "integration", 0, f"{created} created, {updated} updated", staff_id=staff_id)
    else:
        conn.rollback()
    return created, updated


def secure_url(value):
    parts = urlsplit(value)
    return (parts.scheme == "https" and bool(parts.hostname) and not parts.username
            and parts.password is None and not parts.query and not parts.fragment)


def configure_oidc(app, values):
    if not all(values.get(key) for key in OIDC_ENV):
        raise ValueError("Configure all four institutional OIDC settings.")
    issuer = values["ISSUER"]
    callback = values["CALLBACK"]
    if not secure_url(issuer) or not secure_url(callback):
        raise ValueError("OIDC issuer and callback must use HTTPS URLs without credentials or query strings.")
    from authlib.integrations.flask_client import OAuth

    oauth = OAuth(app)
    client = oauth.register(
        "institution",
        client_id=values["CLIENT_ID"],
        client_secret=values["CLIENT_SECRET"],
        server_metadata_url=issuer.rstrip("/") + "/.well-known/openid-configuration",
        client_kwargs={"scope": "openid", "code_challenge_method": "S256", "timeout": 10},
    )
    app.config.update(INSTITUTION_ISSUER=issuer, INSTITUTION_CALLBACK=callback)
    app.extensions["institution_oidc"] = client


def mapped_role(claims):
    claim_name = current_app.config.get("INSTITUTION_ROLE_CLAIM", "roles")
    values = claims.get(claim_name, [])
    if isinstance(values, str):
        values = [values]
    mapping = current_app.config.get("INSTITUTION_ROLE_MAP", {})
    for value in values if isinstance(values, (list, tuple, set)) else []:
        role = mapping.get(str(value))
        if role in ("admin", "librarian"):
            return role
    return None


@integration.route("/institution", methods=("GET", "POST"))
@admin_required
def settings():
    summary = error = None
    issuer = current_app.config.get("INSTITUTION_ISSUER")
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        if request.method == "POST":
            upload = request.files.get("roster")
            try:
                if not upload or not upload.filename:
                    raise ValueError("Choose a roster export.")
                with conn:
                    summary = sync_roster(conn, roster_rows(upload), request.form.get("mode") == "apply")
            except ROSTER_ERRORS as exc:
                error = str(exc) if isinstance(exc, ValueError) else "Could not read or apply the roster. No rows were saved."
        links = conn.execute("""
            SELECT i.*, u.username, m.name FROM institutional_identities i
            LEFT JOIN users u ON u.user_id = i.staff_id LEFT JOIN members m ON m.member_id = i.member_id
            WHERE i.issuer = ? ORDER BY i.identity_id
        """, (issuer,)).fetchall()
        staff = conn.execute("SELECT user_id, username FROM users WHERE active = 1 ORDER BY username").fetchall()
    return render_template("institution.html", summary=summary, error=error, issuer=issuer, links=links, staff=staff,
                           apply=request.form.get("mode") == "apply"), 400 if error else 200


@integration.post("/institution/identities")
@admin_required
def link():
    issuer = current_app.config.get("INSTITUTION_ISSUER")
    subject = request.form.get("subject", "").strip()
    account = request.form.get("account", type=int)
    kind = request.form.get("kind")
    if not issuer or not 1 <= len(subject) <= 255 or not account or not 0 < account < 10**18 or kind not in ("staff", "member"):
        abort(400, "Choose an active account and enter its provider subject.")
    table, column = ("users", "user_id") if kind == "staff" else ("members", "member_id")
    try:
        with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if not conn.execute(f"SELECT 1 FROM {table} WHERE {column} = ? AND active = 1", (account,)).fetchone():
                abort(404)
            identity_id = conn.execute("""
                INSERT INTO institutional_identities (issuer, subject, staff_id, member_id)
                VALUES (?, ?, ?, ?)
            """, (issuer, subject, account if kind == "staff" else None, account if kind == "member" else None)).lastrowid
            staff_event(conn, "Institutional identity linked", "integration", identity_id, f"Linked {kind} account {account}")
    except sqlite3.IntegrityError:
        abort(409, "The provider subject or library account is already linked.")
    return redirect(url_for("integration.settings"))


@integration.post("/institution/identities/<int:identity_id>/unlink")
@admin_required
def unlink(identity_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        result = conn.execute("DELETE FROM institutional_identities WHERE identity_id = ?", (identity_id,))
        if not result.rowcount:
            abort(404)
        staff_event(conn, "Institutional identity unlinked", "integration", identity_id, "Link revoked")
    return redirect(url_for("integration.settings"))


@integration.get("/institution/sign-in")
def start():
    client = current_app.extensions.get("institution_oidc")
    if client is None:
        abort(404)
    from authlib.integrations.base_client import OAuthError
    from requests import RequestException

    try:
        return client.authorize_redirect(current_app.config["INSTITUTION_CALLBACK"])
    except (OAuthError, RequestException):
        abort(502, "The institutional sign-in provider is unavailable.")


@integration.get("/institution/callback")
def callback():
    client = current_app.extensions.get("institution_oidc")
    if client is None:
        abort(404)
    from authlib.integrations.base_client import OAuthError
    from joserfc.errors import JoseError
    from requests import RequestException

    try:
        token = client.authorize_access_token()
    except (OAuthError, JoseError, RequestException, ValueError):
        abort(401, "Institutional sign-in could not be verified. Start again from the sign-in page.")
    claims = token.get("userinfo")
    issuer = current_app.config["INSTITUTION_ISSUER"]
    if not claims or claims.get("iss") != issuer or not isinstance(claims.get("sub"), str) or not claims["sub"]:
        abort(401, "The provider identity could not be verified.")
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        identity = conn.execute("""
            SELECT i.*, u.session_version AS staff_version FROM institutional_identities i
            LEFT JOIN users u ON u.user_id = i.staff_id AND u.active = 1
            LEFT JOIN members m ON m.member_id = i.member_id AND m.active = 1
            WHERE i.issuer = ? AND i.subject = ? AND (u.user_id IS NOT NULL OR m.member_id IS NOT NULL)
        """, (issuer, claims["sub"])).fetchone()
    if identity is None:
        abort(403, "This institutional identity is not linked to an active library account.")
    session.clear()
    session.permanent = True
    session["oidc_link"] = identity["identity_id"]
    session["oidc_version"] = identity["session_version"]
    if identity["staff_id"] is not None:
        role = mapped_role(claims)
        if role:
            with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
                conn.execute("UPDATE users SET role = ? WHERE user_id = ?", (role, identity["staff_id"]))
        session["staff_id"] = identity["staff_id"]
        session["staff_version"] = identity["staff_version"]
        return redirect(url_for("core.index"))
    session["member_id"] = identity["member_id"]
    return redirect(url_for("portal.dashboard"))


def register_integration(app):
    app.register_blueprint(integration)
    app.config["INSTITUTION_ROLE_CLAIM"] = os.environ.get("LIBRARY_OIDC_ROLE_CLAIM", "roles")
    try:
        role_map = json.loads(os.environ.get("LIBRARY_OIDC_ROLE_MAP", "{}"))
        app.config["INSTITUTION_ROLE_MAP"] = role_map if isinstance(role_map, dict) else {}
    except json.JSONDecodeError:
        app.config["INSTITUTION_ROLE_MAP"] = {}
    values = {key: os.environ.get(f"LIBRARY_OIDC_{key}", "") for key in OIDC_ENV}
    if any(values.values()):
        configure_oidc(app, values)

    @app.cli.command("sync-roster")
    @click.argument("file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
    @click.option("--apply", is_flag=True, help="Save the changes after full validation.")
    @click.option("--staff-email", help="Active admin account to attribute a committed sync to.")
    def roster_command(file, apply, staff_email):
        """Sync a CSV or Excel export by institutional ID."""
        try:
            with file.open("rb") as stream, closing(connect_db(app.config["DATABASE"])) as conn, conn:
                actor = conn.execute("""
                    SELECT user_id FROM users WHERE email = ? COLLATE NOCASE AND active = 1 AND role = 'admin'
                """, (staff_email,)).fetchone()
                if apply and actor is None:
                    raise ValueError("An active administrator email is required with --apply.")
                rows = roster_rows(FileStorage(stream=stream, filename=file.name))
                created, updated = sync_roster(conn, rows, apply, actor["user_id"] if actor else None)
        except ROSTER_ERRORS as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(f"{'Committed' if apply else 'Preview'}: {created} new, {updated} existing.")
