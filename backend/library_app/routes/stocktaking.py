from contextlib import closing

from flask import Blueprint, abort, current_app, g, redirect, render_template, request, url_for

from .audit import reason_from_form, staff_event
from .branching import branch_options, owning_branch
from ..database import connect_db
from ..services.branch_access import can_access_branch
from .labels import scanned_id
from .reservations import refresh_title
from .staff import admin_required, permission_required

stock = Blueprint("stock", __name__)


def open_stocktake(conn, stocktake_id):
    record = conn.execute("SELECT * FROM stocktakes WHERE stocktake_id = ?", (stocktake_id,)).fetchone()
    if record is None:
        abort(404)
    if record["closed_at"]:
        abort(409, "This stocktake is closed.")
    if not can_access_branch(conn, g.staff["user_id"], record["branch_id"], "edit"):
        abort(403)
    return record


@stock.route("/stocktaking", methods=("GET", "POST"))
@permission_required("inventory")
def sessions():
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        if request.method == "POST":
            name = request.form.get("name", "").strip()
            shelf = request.form.get("shelf", "").strip()
            if not 1 <= len(name) <= 100 or len(shelf) > 80:
                abort(400, "Enter a stocktake name and a valid shelf.")
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    branch_id = owning_branch(conn, request.form.get("branch_id"))
                except ValueError as exc:
                    abort(400, str(exc))
                stocktake_id = conn.execute(
                    "INSERT INTO stocktakes (name, shelf, opened_by, branch_id) VALUES (?, ?, ?, ?)",
                    (name, shelf, g.staff["user_id"], branch_id),
                ).lastrowid
                conn.execute("""
                    INSERT INTO stocktake_items (stocktake_id, copy_id, expected_shelf)
                    SELECT ?, copy_id, shelf FROM book_copies
                    WHERE status = 'available' AND branch_id = ? AND (? = '' OR shelf = ? COLLATE NOCASE)
                    AND NOT EXISTS (SELECT 1 FROM copy_transfers t WHERE t.copy_id = book_copies.copy_id AND t.state = 'in_transit')
                """, (stocktake_id, branch_id, shelf, shelf))
                staff_event(conn, "Stocktake opened", "stocktake", stocktake_id, name)
            return redirect(url_for("stock.details", stocktake_id=stocktake_id))
        rows = conn.execute("""
            SELECT s.*, br.name AS branch FROM stocktakes s JOIN branches br USING (branch_id)
            ORDER BY stocktake_id DESC
        """).fetchall()
        locations = branch_options(conn)
    return render_template("stocktakes.html", sessions=rows, branches=locations)


@stock.get("/stocktaking/<int:stocktake_id>")
@permission_required("inventory")
def details(stocktake_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        record = conn.execute("""
            SELECT s.*, br.name AS branch FROM stocktakes s JOIN branches br USING (branch_id)
            WHERE stocktake_id = ?
        """, (stocktake_id,)).fetchone()
        if record is None:
            abort(404)
        if not can_access_branch(conn, g.staff["user_id"], record["branch_id"], "view"):
            abort(403)
        rows = conn.execute("""
            SELECT i.*, c.accession, b.title, c.status, c.shelf
            FROM stocktake_items i JOIN book_copies c USING (copy_id) JOIN books b USING (book_id)
            WHERE i.stocktake_id = ? ORDER BY i.outcome <> 'pending', c.accession
        """, (stocktake_id,)).fetchall()
    return render_template("stocktake.html", count=record, items=rows, scanned=request.args.get("scanned"))


@stock.post("/stocktaking/<int:stocktake_id>/scan")
def scan(stocktake_id):
    label = request.form.get("copy", "").strip()
    copy_id = scanned_id("copy", label)
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        open_stocktake(conn, stocktake_id)
        if copy_id is not None:
            copy = conn.execute("SELECT copy_id, accession FROM book_copies WHERE copy_id = ?", (copy_id,)).fetchone()
        else:
            copy = conn.execute("SELECT copy_id, accession FROM book_copies WHERE accession = ?", (label,)).fetchone()
        item = None if copy is None else conn.execute("""
            SELECT outcome FROM stocktake_items WHERE stocktake_id = ? AND copy_id = ?
        """, (stocktake_id, copy["copy_id"])).fetchone()
        if item is None:
            abort(409, "This copy is outside the stocktake snapshot.")
        if item["outcome"] not in ("pending", "seen"):
            abort(409, "This copy has already been reconciled.")
        conn.execute("""
            UPDATE stocktake_items SET outcome = 'seen', recorded_by = ?, recorded_at = CURRENT_TIMESTAMP
            WHERE stocktake_id = ? AND copy_id = ? AND outcome = 'pending'
        """, (g.staff["user_id"], stocktake_id, copy["copy_id"]))
    return redirect(url_for("stock.details", stocktake_id=stocktake_id, scanned=copy["accession"]))


@stock.post("/stocktaking/<int:stocktake_id>/copies/<int:copy_id>")
@admin_required
def reconcile(stocktake_id, copy_id):
    outcome = request.form.get("outcome")
    if outcome not in ("lost", "damaged", "withdrawn", "reviewed"):
        abort(400, "Choose a reconciliation outcome.")
    reason = reason_from_form()
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        stocktake = open_stocktake(conn, stocktake_id)
        item = conn.execute("""
            SELECT i.*, c.status, c.shelf, c.book_id FROM stocktake_items i JOIN book_copies c USING (copy_id)
            WHERE stocktake_id = ? AND copy_id = ?
        """, (stocktake_id, copy_id)).fetchone()
        if not item or item["outcome"] not in ("pending", "seen"):
            abort(409, "This copy is outside the count or has already been reconciled.")
        if outcome != "reviewed":
            changed = conn.execute("""
                UPDATE book_copies SET status = 'withdrawn',
                    lost_at = CASE WHEN ? = 'lost' THEN CURRENT_TIMESTAMP END,
                    damaged_at = CASE WHEN ? = 'damaged' THEN CURRENT_TIMESTAMP END
                WHERE copy_id = ? AND status = 'available' AND shelf = ? AND branch_id = ?
                AND NOT EXISTS (SELECT 1 FROM copy_transfers t WHERE t.copy_id = book_copies.copy_id AND t.state = 'in_transit')
            """, (outcome, outcome, copy_id, item["expected_shelf"], stocktake["branch_id"]))
            if not changed.rowcount:
                abort(409, "The copy's circulation state or shelf changed. Review it before making a decision.")
            refresh_title(conn, item["book_id"])
        conn.execute("""
            UPDATE stocktake_items SET outcome = ?, recorded_by = ?, reason = ?, recorded_at = CURRENT_TIMESTAMP
            WHERE stocktake_id = ? AND copy_id = ?
        """, (outcome, g.staff["user_id"], reason, stocktake_id, copy_id))
        staff_event(conn, f"Stocktake: {outcome}", "copy", copy_id, reason)
    return redirect(url_for("stock.details", stocktake_id=stocktake_id))


@stock.post("/stocktaking/<int:stocktake_id>/close")
@admin_required
def close_stocktake(stocktake_id):
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        open_stocktake(conn, stocktake_id)
        if conn.execute("""
            SELECT 1 FROM stocktake_items WHERE stocktake_id = ? AND outcome = 'pending'
        """, (stocktake_id,)).fetchone():
            abort(409, "Scan or reconcile every outstanding copy first.")
        conn.execute("UPDATE stocktakes SET closed_at = CURRENT_TIMESTAMP WHERE stocktake_id = ?", (stocktake_id,))
        staff_event(conn, "Stocktake closed", "stocktake", stocktake_id, "Inventory reconciled")
    return redirect(url_for("stock.details", stocktake_id=stocktake_id))


@stock.post("/copies/<int:copy_id>/restore")
@admin_required
def restore_copy(copy_id):
    reason = reason_from_form()
    with closing(connect_db(current_app.config["DATABASE"])) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        copy = conn.execute("SELECT * FROM book_copies WHERE copy_id = ?", (copy_id,)).fetchone()
        if not copy or copy["status"] != "withdrawn":
            abort(409, "This copy is already in circulation or was not found.")
        open_loan = conn.execute("""
            SELECT 1 FROM borrowing WHERE copy_id = ? AND return_date IS NULL AND voided_at IS NULL
        """, (copy_id,)).fetchone()
        conn.execute(
            "UPDATE book_copies SET status = ?, lost_at = NULL, damaged_at = NULL WHERE copy_id = ?",
            ("loaned" if open_loan else "available", copy_id),
        )
        refresh_title(conn, copy["book_id"])
        staff_event(conn, "Copy restored", "copy", copy_id, reason)
    return redirect(url_for("catalog.copies", book_id=copy["book_id"]))
