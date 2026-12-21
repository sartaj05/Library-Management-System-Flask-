import csv
from contextlib import closing
from datetime import date
from io import BytesIO, StringIO

from flask import Blueprint, abort, current_app, render_template, request, send_file
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell

from .branching import branch_options, owning_branch
from ..database import connect_db
from .staff import permission_required

reports = Blueprint("reports", __name__)
LOAN_COLUMNS = (
    "Loan ID", "Title", "Accession", "Member", "School ID", "Class", "Department",
    "Checked out", "Due date", "Returned", "Status", "Checkout branch",
)
INVENTORY_COLUMNS = (
    "Title", "Author", "ISBN", "Subject", "Accession", "Shelf", "Added",
    "Status", "Current borrower", "Class", "Department", "Owning branch",
)
DATE_LABELS = {
    "overdue": "Due date", "circulation": "Checkout or return date", "inventory": "Copy added date",
}

LOANS = """
    SELECT l.borrow_id, b.title, c.accession, m.name, m.institution_id, m.class_name, m.department,
        l.borrow_date, l.due_date, l.return_date,
        CASE WHEN l.voided_at IS NOT NULL THEN 'Voided'
             WHEN l.return_date IS NOT NULL THEN 'Returned'
             WHEN l.due_date < ? THEN 'Overdue' ELSE 'Open' END, br.name
    FROM borrowing l LEFT JOIN books b USING (book_id)
    LEFT JOIN members m USING (member_id)
    LEFT JOIN book_copies c USING (copy_id)
    LEFT JOIN branches br ON br.branch_id = l.checkout_branch_id
"""

INVENTORY = """
    SELECT b.title, b.author, b.isbn, b.subject, c.accession, c.shelf, c.added_on,
        CASE WHEN t.transfer_id IS NOT NULL THEN 'In transit'
             WHEN c.lost_at IS NOT NULL THEN 'Lost'
             WHEN c.damaged_at IS NOT NULL THEN 'Damaged'
             WHEN r.reservation_id IS NOT NULL THEN 'Reserved'
             ELSE c.status END, m.name, m.class_name, m.department, br.name
    FROM book_copies c JOIN books b USING (book_id)
    JOIN branches br ON br.branch_id = c.branch_id
    LEFT JOIN copy_transfers t ON t.copy_id = c.copy_id AND t.state = 'in_transit'
    LEFT JOIN borrowing l ON l.copy_id = c.copy_id AND l.return_date IS NULL AND l.voided_at IS NULL
    LEFT JOIN members m ON m.member_id = l.member_id
    LEFT JOIN reservations r ON r.copy_id = c.copy_id AND r.status = 'ready'
        AND r.expires_at > CURRENT_TIMESTAMP
"""


def filter_dates():
    start, end = request.args.get("start", ""), request.args.get("end", "")
    try:
        start = date.fromisoformat(start).isoformat() if start else None
        end = date.fromisoformat(end).isoformat() if end else None
    except ValueError:
        abort(400, "Enter valid report dates.")
    if start and end and start > end:
        abort(400, "The start date must be on or before the end date.")
    return start, end


def date_range(field):
    return f"((? IS NULL OR {field} >= ?) AND (? IS NULL OR {field} <= ?))"


def report_query(kind, start, end, class_name, department, branch_id=None):
    today = date.today().isoformat()
    conditions = ["(? = '' OR m.class_name = ? COLLATE NOCASE)", "(? = '' OR m.department = ? COLLATE NOCASE)"]
    params = [] if kind == "inventory" else [today]
    params.extend((class_name, class_name, department, department, branch_id, branch_id))
    conditions.append('(? IS NULL OR br.branch_id = ?)')
    date_params = (start, start, end, end)
    if kind == "inventory":
        sql, order, columns = INVENTORY, "b.title COLLATE NOCASE, c.accession", INVENTORY_COLUMNS
        conditions.append(date_range("c.added_on"))
        params.extend(date_params)
    elif kind == "overdue":
        sql, order, columns = LOANS, "l.due_date, l.borrow_id", LOAN_COLUMNS
        conditions.append("l.return_date IS NULL AND l.voided_at IS NULL AND l.due_date < ?")
        conditions.append(date_range("l.due_date"))
        params.extend((today, *date_params))
    else:
        sql, order, columns = LOANS, "l.borrow_date DESC, l.borrow_id DESC", LOAN_COLUMNS
        conditions.append(f"({date_range('date(l.borrow_date)')} OR {date_range('date(l.return_date)')})")
        params.extend((*date_params, *date_params))
    sql += " WHERE " + " AND ".join(conditions) + " ORDER BY " + order
    return sql, params, columns


def csv_value(value):
    if isinstance(value, str) and (value[:1] in ("\t", "\r", "\n") or value.lstrip()[:1] in ("=", "+", "-", "@")):
        return "'" + value
    return value


def export_report(kind, format_name, columns, rows):
    if format_name == "csv":
        output = StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(columns)
        writer.writerows([csv_value(value) for value in row] for row in rows)
        data = BytesIO(output.getvalue().encode("utf-8-sig"))
        mimetype = "text/csv"
    else:
        book = Workbook(write_only=True)
        sheet = book.create_sheet(kind.capitalize())
        sheet.freeze_panes = "A2"
        sheet.append(columns)
        for row in rows:
            cells = []
            for value in row:
                cell = WriteOnlyCell(sheet, value=value)
                if isinstance(value, str):
                    cell.data_type = "s"
                cells.append(cell)
            sheet.append(cells)
        data = BytesIO()
        book.save(data)
        data.seek(0)
        mimetype = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    return send_file(data, mimetype=mimetype, as_attachment=True, download_name=f"{kind}-report.{format_name}")


@reports.get("/reports")
@permission_required("reports")
def overview():
    kind = request.args.get("kind", "overdue")
    format_name = request.args.get("format")
    if kind not in DATE_LABELS or format_name not in (None, "csv", "xlsx"):
        abort(400, "Choose a supported report and export format.")
    start, end = filter_dates()
    class_name = request.args.get("class_name", "").strip()[:80]
    department = request.args.get("department", "").strip()[:80]
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        try:
            choice = request.args.get("branch_id")
            branch_id = owning_branch(conn, choice, capability="view") if choice else None
        except ValueError as exc:
            abort(400, str(exc))
        sql, params, columns = report_query(kind, start, end, class_name, department, branch_id)
        if format_name:
            return export_report(kind, format_name, columns, conn.execute(sql, params))
        rows = conn.execute(sql + " LIMIT 101", params).fetchall()
        classes = [row[0] for row in conn.execute("SELECT DISTINCT class_name FROM members WHERE class_name <> '' ORDER BY class_name")]
        locations = branch_options(conn, "view")
        departments = [row[0] for row in conn.execute("SELECT DISTINCT department FROM members WHERE department <> '' ORDER BY department")]
    return render_template("reports.html", kind=kind, labels=DATE_LABELS, columns=columns,
                           rows=rows[:100], more=len(rows) > 100, start=start, end=end,
                           class_name=class_name, department=department, classes=classes, departments=departments,
                           branches=locations, branch_id=branch_id)
