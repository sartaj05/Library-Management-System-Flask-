import csv
import json
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from io import BytesIO, StringIO

from flask import Blueprint, abort, current_app, g, jsonify, redirect, render_template, request, send_file, url_for
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell

from .branching import branch_options, owning_branch
from ..database import connect_db
from ..queue import configured_queue
from .staff import admin_required, permission_required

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


def parse_report_filters(conn, source):
    kind = str(source.get("kind", ""))
    if kind not in DATE_LABELS:
        raise ValueError("Choose a supported report.")
    try:
        start = date.fromisoformat(str(source.get("start", ""))) if source.get("start") else None
        end = date.fromisoformat(str(source.get("end", ""))) if source.get("end") else None
    except ValueError as exc:
        raise ValueError("Enter valid report dates.") from exc
    if start and end and start > end:
        raise ValueError("The start date must be on or before the end date.")
    branch_value = source.get("branch_id", "")
    branch_id = owning_branch(conn, branch_value, capability="view") if branch_value else None
    return kind, {
        "start": start.isoformat() if start else None,
        "end": end.isoformat() if end else None,
        "class_name": str(source.get("class_name", "")).strip()[:80],
        "department": str(source.get("department", "")).strip()[:80],
        "branch_id": branch_id,
    }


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
    data, mimetype = report_bytes(format_name, kind, columns, rows)
    return send_file(BytesIO(data), mimetype=mimetype, as_attachment=True, download_name=f"{kind}-report.{format_name}")


def report_bytes(format_name, kind, columns, rows):
    if format_name == "csv":
        output = StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(columns)
        writer.writerows([csv_value(value) for value in row] for row in rows)
        data = output.getvalue().encode("utf-8-sig")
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
        data_file = BytesIO()
        book.save(data_file)
        data = data_file.getvalue()
        mimetype = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    return data, mimetype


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


def _schedule_timestamp(value=None):
    return (value or datetime.now(timezone.utc)).strftime("%Y-%m-%d %H:%M:%S")


def _next_schedule_time(value, frequency):
    if frequency == "daily":
        return value + timedelta(days=1)
    if frequency == "weekly":
        return value + timedelta(days=7)
    month = value.month + 1
    year = value.year + (month - 1) // 12
    month = ((month - 1) % 12) + 1
    return value.replace(year=year, month=month)


@reports.route("/report-schedules", methods=("GET", "POST"))
@admin_required
def schedules():
    error = None
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        if request.method == "POST":
            name = request.form.get("name", "").strip()
            kind = request.form.get("kind", "")
            format_name = request.form.get("format", "")
            frequency = request.form.get("frequency", "")
            if not 1 <= len(name) <= 100 or kind not in DATE_LABELS or format_name not in ("csv", "xlsx") or frequency not in ("daily", "weekly", "monthly"):
                error = "Enter a schedule name and choose a valid report, format, and frequency."
            else:
                try:
                    start = date.fromisoformat(request.form.get("start", "")).isoformat() if request.form.get("start") else None
                    end = date.fromisoformat(request.form.get("end", "")).isoformat() if request.form.get("end") else None
                    branch_id = owning_branch(conn, request.form.get("branch_id"), capability="view") if request.form.get("branch_id") else None
                    if start and end and start > end:
                        raise ValueError("The start date must be on or before the end date.")
                except ValueError as exc:
                    error = str(exc)
                else:
                    filters = {
                        "start": start, "end": end,
                        "class_name": request.form.get("class_name", "").strip()[:80],
                        "department": request.form.get("department", "").strip()[:80],
                        "branch_id": branch_id,
                    }
                    with conn:
                        conn.execute("""
                            INSERT INTO report_schedules
                                (staff_id, name, kind, format, frequency, filters, next_run_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?)
                        """, (g.staff["user_id"], name, kind, format_name, frequency,
                              json.dumps(filters), _schedule_timestamp()))
                    return redirect(url_for("reports.schedules"))
        rows = conn.execute("SELECT * FROM report_schedules ORDER BY active DESC, next_run_at, name").fetchall()
        locations = branch_options(conn, "view")
    return render_template("report-schedules.html", schedules=rows, branches=locations,
                           labels=DATE_LABELS, error=error), 400 if error else 200


@reports.post("/report-schedules/<int:schedule_id>/toggle")
@admin_required
def toggle_schedule(schedule_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        changed = conn.execute(
            "UPDATE report_schedules SET active = CASE active WHEN 1 THEN 0 ELSE 1 END WHERE schedule_id = ?",
            (schedule_id,),
        )
        if not changed.rowcount:
            abort(404)
    return redirect(url_for("reports.schedules"))


@reports.post("/reports/export")
@permission_required("reports")
def queue_export():
    data = request.get_json(silent=True) or request.form
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        try:
            kind, filters = parse_report_filters(conn, data)
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
    format_name = str(data.get("format", ""))
    if format_name not in ("csv", "xlsx"):
        return jsonify(error="Choose CSV or Excel format."), 400
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        job_id = conn.execute(
            "INSERT INTO export_jobs (staff_id, kind, format, filters) VALUES (?, ?, ?, ?)",
            (g.staff["user_id"], kind, format_name, json.dumps(filters)),
        ).lastrowid
    queued_with_redis = False
    try:
        queue = configured_queue()
        if queue:
            queue.enqueue("exports", {"job_id": job_id})
            queued_with_redis = True
    except (ImportError, OSError, RuntimeError, ValueError):
        current_app.logger.warning("Redis export queue unavailable; database worker fallback remains active.")
    if request.is_json:
        return jsonify(job_id=job_id, status="queued", queued_with_redis=queued_with_redis), 202
    return redirect(url_for("reports.export_jobs"))


@reports.get("/report-export-jobs")
@permission_required("reports")
def export_jobs():
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        rows = conn.execute(
            "SELECT * FROM export_jobs WHERE staff_id = ? ORDER BY job_id DESC LIMIT 100", (g.staff["user_id"],)
        ).fetchall()
    return render_template("export-jobs.html", jobs=rows)
