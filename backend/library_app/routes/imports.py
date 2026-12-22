import csv
import json
import sqlite3
from contextlib import closing
from datetime import datetime
from io import BytesIO, StringIO
from pathlib import Path
from secrets import token_urlsafe
from zipfile import BadZipFile, ZipFile

from flask import Blueprint, abort, current_app, g, redirect, render_template, request, url_for
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from defusedxml.common import DefusedXmlException
from xml.etree.ElementTree import ParseError

from .catalog import book_metadata, insert_copy
from .audit import staff_event
from .branching import transfer_pending
from ..database import connect_db
from ..services.authority_records import resolve_authority
from .members import save_member
from .reservations import refresh_title
from .staff import admin_required

imports = Blueprint("imports", __name__)
REQUIRED_COLUMNS = {
    "books": ("title", "author"),
    "copies": ("title", "author", "accession"),
    "members": ("name",),
    "inventory": ("accession",),
}
OPTIONAL_COLUMNS = {
    "books": ("isbn", "subject"),
    "copies": ("shelf", "branch_code"),
    "members": ("email", "member_type", "institution_id", "class_name", "section", "department", "expires_on"),
    "inventory": ("shelf", "branch_code", "status", "reason"),
}
MAX_ROWS = 2000
MAX_FILE_BYTES = 1024 * 1024
MAX_EXPANDED_BYTES = 16 * 1024 * 1024


def spreadsheet_rows(upload):
    suffix = Path(upload.filename).suffix.lower()
    data = upload.stream.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("Choose a file no larger than 1 MB.")
    if suffix == ".csv":
        yield from csv.reader(StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
        return
    if suffix != ".xlsx":
        raise ValueError("Choose a UTF-8 CSV or .xlsx file.")
    with ZipFile(BytesIO(data)) as archive:
        entries = archive.infolist()
        if len(entries) > 1000 or sum(entry.file_size for entry in entries) > MAX_EXPANDED_BYTES:
            raise ValueError("The Excel workbook is too large when expanded.")
    workbook = load_workbook(BytesIO(data), read_only=True, keep_links=False)
    try:
        if not workbook.worksheets:
            raise ValueError("The Excel workbook contains no worksheets.")
        worksheet = workbook.worksheets[0]
        worksheet.reset_dimensions()
        for cells in worksheet.iter_rows(max_col=32):
            if any(cell.data_type == "f" for cell in cells):
                raise ValueError("Replace Excel formulas with values before importing.")
            yield tuple(cell.value.date() if isinstance(cell.value, datetime) else cell.value for cell in cells)
    finally:
        workbook.close()


def read_upload(upload, kind, required_columns=REQUIRED_COLUMNS, optional_columns=OPTIONAL_COLUMNS):
    with closing(spreadsheet_rows(upload)) as rows:
        headers = [str(cell or "").strip().lower() for cell in next(rows, ())]
        while headers and not headers[-1]:
            headers.pop()
        required = set(required_columns[kind])
        allowed = required | set(optional_columns[kind])
        if not required.issubset(headers) or len(set(headers)) != len(headers) or not set(headers) <= allowed:
            raise ValueError(f"Expected required headers: {', '.join(required_columns[kind])}.")
        result = []
        for number, row in enumerate(rows, start=2):
            if number > MAX_ROWS + 1:
                raise ValueError(f"Split files into groups of at most {MAX_ROWS} rows.")
            values = ["" if cell is None else str(cell).strip() for cell in row]
            if not any(values):
                continue
            if any(values[len(headers):]) or any(len(value) > 254 for value in values):
                raise ValueError(f"Row {number} has extra columns or a value longer than 254 characters.")
            record = {header: values[index] if index < len(values) else "" for index, header in enumerate(headers)}
            result.append((number, record))
    if not result:
        raise ValueError("The spreadsheet has no data rows.")
    return result


def save_row(conn, kind, row):
    if not all(row.get(key) for key in REQUIRED_COLUMNS[kind]):
        raise ValueError("Fill in every required field.")
    if kind == "members":
        save_member(conn, row)
        return
    if kind == "inventory":
        update_inventory_row(conn, row)
        return

    matches = conn.execute(
        "SELECT book_id FROM books WHERE title = ? COLLATE NOCASE AND author = ? COLLATE NOCASE",
        (row["title"], row["author"]),
    ).fetchall()
    if kind == "books":
        if matches:
            raise ValueError("This title and author already exist.")
        metadata = book_metadata(row.get("isbn", ""), row.get("subject", ""))
        book_id = conn.execute(
            "INSERT INTO books (title, author, available_copies, isbn, subject) VALUES (?, ?, 0, ?, ?)",
            (row["title"], row["author"], *metadata),
        ).lastrowid
        author_id, author = resolve_authority(conn, "author", None, row["author"], g.staff["user_id"])
        subject_id, subject = resolve_authority(conn, "subject", None, metadata[1], g.staff["user_id"])
        conn.execute(
            """UPDATE books SET author = ?, subject = ?, author_authority_id = ?, subject_authority_id = ?
               WHERE book_id = ?""",
            (author, subject, author_id, subject_id, book_id),
        )
    else:
        if len(matches) != 1:
            raise ValueError("Match one existing title and author. Import the books first.")
        branch_code = row.get("branch_code") or "MAIN"
        branch = conn.execute("SELECT branch_id FROM branches WHERE code = ?", (branch_code,)).fetchone()
        if branch is None:
            raise ValueError("The branch code is not registered.")
        insert_copy(conn, matches[0]["book_id"], row["accession"], row.get("shelf", ""), branch["branch_id"])


def update_inventory_row(conn, row):
    accession = row["accession"].strip().upper()
    copy = conn.execute(
        "SELECT copy_id, book_id, status, branch_id FROM book_copies WHERE accession = ? COLLATE NOCASE",
        (accession,),
    ).fetchone()
    if copy is None:
        raise ValueError("The accession number is not registered.")
    if transfer_pending(conn, copy["copy_id"]):
        raise ValueError("Finish the copy transfer before updating this record.")
    has_shelf = "shelf" in row
    has_branch = "branch_code" in row and bool(row.get("branch_code"))
    has_status = "status" in row and bool(row.get("status"))
    if not any((has_shelf, has_branch, has_status)):
        raise ValueError("Provide a shelf, branch_code, or status value to update.")
    if len(row.get("shelf", "")) > 80:
        raise ValueError("Shelf location must contain at most 80 characters.")
    status = row.get("status", "").lower()
    if has_status and status not in ("available", "withdrawn"):
        raise ValueError("Bulk updates may set status to available or withdrawn only.")
    if (has_branch or has_status) and conn.execute(
        "SELECT 1 FROM borrowing WHERE copy_id = ? AND return_date IS NULL AND voided_at IS NULL",
        (copy["copy_id"],),
    ).fetchone():
        raise ValueError("A loaned copy cannot have its branch or status changed.")
    branch_id = copy["branch_id"]
    if has_branch:
        branch_code = row["branch_code"].strip().upper()
        branch = conn.execute("SELECT branch_id FROM branches WHERE code = ?", (branch_code,)).fetchone()
        if branch is None:
            raise ValueError("The branch code is not registered.")
        branch_id = branch["branch_id"]
    shelf = row.get("shelf", "") if has_shelf else None
    new_status = status if has_status else copy["status"]
    conn.execute(
        "UPDATE book_copies SET shelf = COALESCE(?, shelf), branch_id = ?, status = ? WHERE copy_id = ?",
        (shelf, branch_id, new_status, copy["copy_id"]),
    )
    if has_status and status == "available":
        conn.execute("UPDATE book_copies SET lost_at = NULL, damaged_at = NULL WHERE copy_id = ?", (copy["copy_id"],))
    reason = row.get("reason", "Bulk inventory update")[:500] or "Bulk inventory update"
    staff_event(conn, "Bulk inventory update", "copy", copy["copy_id"], reason)
    refresh_title(conn, copy["book_id"])


def validate_and_insert(conn, kind, rows):
    errors = []
    for number, row in rows:
        try:
            save_row(conn, kind, row)
        except ValueError as exc:
            errors.append((number, str(exc)))
        except sqlite3.IntegrityError:
            errors.append((number, "Duplicate accession or member information."))
    return errors


def import_page(**context):
    context.setdefault("errors_by_row", {})
    context.setdefault("valid_count", None)
    context.setdefault("error_count", 0)
    return render_template(
        "imports.html", required=REQUIRED_COLUMNS, optional=OPTIONAL_COLUMNS, **context
    )


@imports.route("/imports", methods=("GET", "POST"))
@admin_required
def upload():
    if request.method == "GET":
        return import_page()
    kind = request.form.get("kind")
    file = request.files.get("sheet")
    if kind not in REQUIRED_COLUMNS or not file or not file.filename:
        return import_page(error="Choose an import type and a spreadsheet."), 400
    try:
        rows = read_upload(file, kind)
    except (ValueError, UnicodeError, csv.Error, BadZipFile, InvalidFileException, KeyError,
            DefusedXmlException, ParseError, OSError, RuntimeError):
        return import_page(error="Import failed. Check the displayed headers, file format, formulas, and row limits."), 400

    dry_run = request.form.get("mode") == "dry-run"
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("SAVEPOINT preview_rows")
        errors = validate_and_insert(conn, kind, rows)
        conn.execute("ROLLBACK TO preview_rows")
        conn.execute("RELEASE preview_rows")
        token = None
        if not dry_run:
            conn.execute("DELETE FROM import_batches WHERE expires_at <= CURRENT_TIMESTAMP")
        if not errors and not dry_run:
            token = token_urlsafe(32)
            conn.execute("""
                INSERT INTO import_batches (token, staff_id, kind, payload, expires_at)
                VALUES (?, ?, ?, ?, datetime('now', '+15 minutes'))
            """, (token, g.staff["user_id"], kind, json.dumps(rows)))
    success = "Dry run complete: no database rows were changed." if dry_run and not errors else None
    return import_page(kind=kind, count=len(rows), rows=rows[:10], errors=errors[:100],
                       errors_by_row=dict(errors), valid_count=len(rows) - len(errors),
                       error_count=len(errors), token=token, success=success, dry_run=dry_run)


@imports.post("/imports/commit")
@admin_required
def confirm():
    token = request.form.get("token", "")
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        batch = conn.execute("""
            SELECT kind, payload FROM import_batches
            WHERE token = ? AND staff_id = ? AND expires_at > CURRENT_TIMESTAMP
        """, (token, g.staff["user_id"])).fetchone()
        if batch is None:
            abort(409, "This preview already ran or expired. Upload the spreadsheet again.")
        rows = json.loads(batch["payload"])
        errors = validate_and_insert(conn, batch["kind"], rows)
        if errors:
            conn.rollback()
            return import_page(kind=batch["kind"], count=len(rows), rows=rows[:10], errors=errors[:100],
                               errors_by_row=dict(errors), valid_count=len(rows) - len(errors),
                               error_count=len(errors), error="Records changed after the preview. No rows were imported."), 409
        conn.execute("DELETE FROM import_batches WHERE token = ?", (token,))
    return redirect(url_for("imports.complete", count=len(rows), kind=batch["kind"]))


@imports.get("/imports/complete/<kind>/<int:count>")
@admin_required
def complete(kind, count):
    if kind not in REQUIRED_COLUMNS:
        abort(404)
    return import_page(success=f"Imported {count} {kind}.")
