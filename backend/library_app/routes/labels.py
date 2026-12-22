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
PAGE_SIZE = 48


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
    if kind not in PREFIXES or page < 1 or page > 100000:
        abort(400)
    if kind == "copy":
        query = """
            SELECT c.copy_id AS id, c.accession AS reference, b.title AS name
            FROM book_copies c JOIN books b USING (book_id)
            WHERE c.status <> 'withdrawn' AND (? IS NULL OR c.copy_id = ?)
            AND (? IS NULL OR b.book_id = ?) ORDER BY c.copy_id
        """
        params = (item, item, book_id, book_id)
    else:
        query = """
            SELECT member_id AS id, COALESCE(institution_id, CAST(member_id AS TEXT)) AS reference, name
            FROM members WHERE active = 1 AND (? IS NULL OR member_id = ?) ORDER BY member_id
        """
        params = (item, item)
    with closing(connect_db(current_app.config["DATABASE"])) as conn:
        records = conn.execute(query + " LIMIT ? OFFSET ?", (*params, PAGE_SIZE + 1, (page - 1) * PAGE_SIZE)).fetchall()
    return render_template("labels.html", records=records[:PAGE_SIZE], more=len(records) > PAGE_SIZE,
                           kind=kind, page=page, item=item, book_id=book_id, label_code=label_code)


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
