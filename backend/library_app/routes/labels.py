import re
from contextlib import closing

from flask import Blueprint, Response, abort, current_app, render_template, request
from reportlab.graphics import renderSVG
from reportlab.graphics.barcode import createBarcodeDrawing
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing

from ..database import connect_db

labels = Blueprint("labels", __name__)
PREFIXES = {"copy": "LIB-C", "member": "LIB-M"}
PAGE_SIZES = (48, 96, 192, 500)


def label_code(kind, item_id):
    return f"{PREFIXES[kind]}-{item_id}"


def scanned_id(kind, text):
    if not isinstance(text, str):
        return None
    match = re.fullmatch(PREFIXES[kind] + r"-([1-9][0-9]{0,17})", text.strip(), re.IGNORECASE)
    return int(match[1]) if match else None


@labels.get("/labels")
def print_labels():
    kind = request.args.get("kind", "copy")
    page = request.args.get("page", 1, type=int)
    item = request.args.get("item", type=int)
    book_id = request.args.get("book_id", type=int)
    start_id = request.args.get("start_id", type=int)
    end_id = request.args.get("end_id", type=int)
    batch_size = request.args.get("batch_size", 48, type=int)
    if kind not in PREFIXES or page < 1 or page > 100000 or batch_size not in PAGE_SIZES:
        abort(400)
    if start_id is not None and start_id < 1 or end_id is not None and end_id < 1 or start_id and end_id and start_id > end_id:
        abort(400, "Choose a valid label ID range.")
    if kind == "copy":
        filters = ["c.status <> 'withdrawn'"]
        params = []
        if item is not None:
            filters.append("c.copy_id = ?")
            params.append(item)
        if book_id is not None:
            filters.append("b.book_id = ?")
            params.append(book_id)
        if start_id is not None:
            filters.append("c.copy_id >= ?")
            params.append(start_id)
        if end_id is not None:
            filters.append("c.copy_id <= ?")
            params.append(end_id)
        query = f"""
            SELECT c.copy_id AS id, c.accession AS reference, b.title AS name
            FROM book_copies c JOIN books b USING (book_id)
            WHERE {' AND '.join(filters)} ORDER BY c.copy_id
        """
    else:
        filters = ["active = 1"]
        params = []
        if item is not None:
            filters.append("member_id = ?")
            params.append(item)
        if start_id is not None:
            filters.append("member_id >= ?")
            params.append(start_id)
        if end_id is not None:
            filters.append("member_id <= ?")
            params.append(end_id)
        query = f"""
            SELECT member_id AS id, COALESCE(institution_id, CAST(member_id AS TEXT)) AS reference, name
            FROM members WHERE {' AND '.join(filters)} ORDER BY member_id
        """
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        records = conn.execute(query + " LIMIT ? OFFSET ?", (*params, batch_size + 1, (page - 1) * batch_size)).fetchall()
    return render_template("labels.html", records=records[:batch_size], more=len(records) > batch_size,
                           kind=kind, page=page, item=item, book_id=book_id, start_id=start_id, end_id=end_id,
                           batch_size=batch_size, label_code=label_code)


@labels.get("/labels/<kind>/<int:item_id>.svg")
def barcode(kind, item_id):
    if kind not in PREFIXES or not 0 < item_id < 10**18:
        abort(404)
    drawing = createBarcodeDrawing("Code128", value=label_code(kind, item_id), barWidth=0.8, barHeight=28)
    return Response(drawing.asString("svg"), mimetype="image/svg+xml")


@labels.get("/labels/<kind>/<int:item_id>.qr.svg")
def qr_code(kind, item_id):
    if kind not in PREFIXES or not 0 < item_id < 10**18:
        abort(404)
    drawing = Drawing(96, 96)
    qr = QrCodeWidget(label_code(kind, item_id))
    qr.barWidth = 88
    qr.barHeight = 88
    drawing.add(qr)
    return Response(renderSVG.drawToString(drawing), mimetype="image/svg+xml")
