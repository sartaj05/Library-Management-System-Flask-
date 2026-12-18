import sqlite3
from contextlib import closing

from flask import Blueprint, abort, current_app, redirect, render_template, request, url_for

from database import connect_db
from staff import admin_required

catalog = Blueprint("catalog", __name__)


def insert_copy(conn, book_id, accession, shelf):
    accession = accession.strip().upper()
    shelf = shelf.strip()
    if not 1 <= len(accession) <= 64 or not all(character.isprintable() for character in accession):
        raise ValueError("Enter an accession number of 1 to 64 characters.")
    if len(shelf) > 80:
        raise ValueError("Shelf location must contain at most 80 characters.")
    return conn.execute(
        "INSERT INTO book_copies (book_id, accession, shelf) VALUES (?, ?, ?)",
        (book_id, accession, shelf),
    ).lastrowid


@catalog.route("/books/<int:book_id>/copies", methods=("GET", "POST"))
def copies(book_id):
    error = None
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        book = conn.execute("SELECT book_id, title, author FROM books WHERE book_id = ?", (book_id,)).fetchone()
        if book is None:
            abort(404)
        if request.method == "POST":
            try:
                with conn:
                    insert_copy(conn, book_id, request.form.get("accession", ""), request.form.get("shelf", ""))
            except ValueError as exc:
                error = str(exc)
            except sqlite3.IntegrityError:
                error = "That accession number is already in use."
            else:
                return redirect(url_for("catalog.copies", book_id=book_id))
        inventory = conn.execute(
            "SELECT * FROM book_copies WHERE book_id = ? ORDER BY accession", (book_id,)
        ).fetchall()
    return render_template("copies.html", book=book, copies=inventory, error=error), 400 if error else 200


@catalog.post("/copies/<int:copy_id>/shelf")
def move_copy(copy_id):
    shelf = request.form.get("shelf", "").strip()
    if len(shelf) > 80:
        abort(400, "Shelf location must contain at most 80 characters.")
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        copy = conn.execute(
            "UPDATE book_copies SET shelf = ? WHERE copy_id = ?", (shelf, copy_id)
        )
        if not copy.rowcount:
            abort(404)
        book_id = conn.execute("SELECT book_id FROM book_copies WHERE copy_id = ?", (copy_id,)).fetchone()[0]
    return redirect(url_for("catalog.copies", book_id=book_id))


@catalog.post("/copies/<int:copy_id>/withdraw")
@admin_required
def withdraw_copy(copy_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        copy = conn.execute(
            "UPDATE book_copies SET status = 'withdrawn' WHERE copy_id = ? AND status = 'available'", (copy_id,)
        )
        if not copy.rowcount:
            abort(409, "Only available copies can be withdrawn.")
        book_id = conn.execute("SELECT book_id FROM book_copies WHERE copy_id = ?", (copy_id,)).fetchone()[0]
    return redirect(url_for("catalog.copies", book_id=book_id))
