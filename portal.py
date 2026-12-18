from contextlib import closing
from datetime import date

from flask import Blueprint, abort, current_app, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from circulation import extend_loan
from database import connect_db
from members import eligibility_error

portal = Blueprint("portal", __name__)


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
    return redirect(url_for("portal.dashboard"))


@portal.get("/member")
def dashboard():
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        loans = conn.execute("""
            SELECT l.*, COALESCE(b.title, '(Archived title)') AS title, c.accession,
                   f.fees, w.waived_at
            FROM borrowing l LEFT JOIN books b USING (book_id)
            LEFT JOIN book_copies c USING (copy_id)
            LEFT JOIN latefee f USING (borrow_id)
            LEFT JOIN fine_waivers w USING (borrow_id)
            WHERE l.member_id = ? ORDER BY l.borrow_id DESC
        """, (g.member["member_id"],)).fetchall()
        total = sum(loan["fees"] for loan in loans if loan["fees"] and not loan["waived_at"])
    return render_template("portal.html", loans=loans, balance=total, today=date.today().isoformat(),
                           eligible=not eligibility_error(g.member))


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
        try:
            new_due = extend_loan(conn, loan)
        except ValueError as exc:
            abort(409, str(exc))
        conn.execute(
            "INSERT INTO member_renewals (borrow_id, old_due_date, new_due_date) VALUES (?, ?, ?)",
            (borrow_id, loan["due_date"], new_due),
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
    session.clear()
    return redirect(url_for("portal.sign_in"))
