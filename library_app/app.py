import os
import sqlite3
from contextlib import closing
from io import BytesIO
from secrets import token_hex

from flask import Flask, jsonify, render_template, request, send_file
from matplotlib.figure import Figure

from .database import DEFAULT_DATABASE, MIGRATIONS, connect_db
from .routes.acquisitions import acquisitions
from .routes.audit import audit
from .routes.branching import branch_options, branches, owning_branch
from .routes.catalog import book_metadata, catalog, insert_copy
from .routes.circulation import CirculationError, available_copy, check_in, check_out, circulation
from .routes.finance import finance
from .routes.imports import imports
from .routes.integration import register_integration
from .routes.labels import labels, scanned_id
from .routes.members import members
from .routes.portal import portal
from .routes.reminders import reminders
from .routes.reports import reports
from .routes.reservations import holds, refresh_title
from .routes.semesters import semesters
from .routes.staff import register_staff
from .routes.stocktaking import stock

app = Flask(__name__)
app.config.update(
    DATABASE=os.environ.get("LIBRARY_DATABASE") or DEFAULT_DATABASE,
    SECRET_KEY=os.environ.get("LIBRARY_SECRET_KEY") or token_hex(32),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("LIBRARY_SECURE_COOKIE") == "1",
    PERMANENT_SESSION_LIFETIME=8 * 60 * 60,
    MAX_CONTENT_LENGTH=2 * 1024 * 1024,
)
register_staff(app)
register_integration(app)
app.register_blueprint(catalog)
app.register_blueprint(audit)
app.register_blueprint(branches)
app.register_blueprint(acquisitions)
app.register_blueprint(finance)
app.register_blueprint(circulation)
app.register_blueprint(imports)
app.register_blueprint(labels)
app.register_blueprint(members)
app.register_blueprint(portal)
app.register_blueprint(reminders)
app.register_blueprint(reports)
app.register_blueprint(holds)
app.register_blueprint(stock)
app.register_blueprint(semesters)


def get_db_connection():
    return connect_db(app.config["DATABASE"])


# Example route for homepage
@app.route('/index')
def index():
    return render_template('index.html')
@app.route('/addBook')
def addbook():
    with closing(get_db_connection()) as conn:
        return render_template('add-book.html', branches=branch_options(conn))
@app.route('/register')
def register():
    return render_template('register-member.html')
@app.route('/borrow')
def borrow():
    return render_template('borrow-book.html')
@app.route('/return')
def returnbook():
    return render_template('return-book.html')
@app.route('/history')
def history():
    return render_template('view-borrowing-history.html')
@app.route('/status')
def status():
    return render_template('borrowing-stats.html')
@app.post("/addbook")
def add_book():
    title = request.form.get("bookTitle", "").strip()
    author = request.form.get("bookAuthor", "").strip()
    try:
        copies = int(request.form.get("availableCopies", ""))
    except ValueError:
        return jsonify(error="Enter the number of copies."), 400
    try:
        isbn, subject = book_metadata(request.form.get("isbn", ""), request.form.get("subject", ""))
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    if not title or not author or not 0 <= copies <= 1000:
        return jsonify(error="Enter a title, author, and a copy count between 0 and 1000."), 400

    with closing(get_db_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            branch_id = owning_branch(conn, request.form.get("branch_id"))
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        if conn.execute("SELECT 1 FROM books WHERE title = ? COLLATE NOCASE AND author = ? COLLATE NOCASE", (title, author)).fetchone():
            return jsonify(error="This title and author are already in the catalog."), 409
        book_id = conn.execute(
            "INSERT INTO books (title, author, available_copies, isbn, subject) VALUES (?, ?, ?, ?, ?)",
            (title, author, copies, isbn, subject),
        ).lastrowid
        for number in range(1, copies + 1):
            initial = f"BOOK-{book_id}-{number:03d}"
            accession = initial
            suffix = 1
            while conn.execute("SELECT 1 FROM book_copies WHERE accession = ?", (accession,)).fetchone():
                accession = f"{initial}-{suffix}"
                suffix += 1
            insert_copy(conn, book_id, accession, "", branch_id)
    return jsonify(message="Book added successfully"), 200


@app.get("/books")
def get_books():
    with closing(get_db_connection()) as conn:
        books = conn.execute("""
            SELECT b.book_id AS id, b.title, b.author,
                   COUNT(CASE WHEN c.status = 'available' AND r.reservation_id IS NULL AND t.transfer_id IS NULL THEN 1 END) AS availableCopies,
                   COUNT(CASE WHEN c.status <> 'withdrawn' THEN 1 END) AS totalCopies
            FROM books b LEFT JOIN book_copies c ON c.book_id = b.book_id
            LEFT JOIN reservations r ON r.copy_id = c.copy_id AND r.status = 'ready' AND r.expires_at > CURRENT_TIMESTAMP
            LEFT JOIN copy_transfers t ON t.copy_id = c.copy_id AND t.state = 'in_transit'
            GROUP BY b.book_id ORDER BY b.title, b.author
        """).fetchall()
    return jsonify([dict(book) for book in books])


@app.delete("/removebook/<int:book_id>")
def remove_book(book_id):
    with closing(get_db_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("""
            SELECT 1 FROM book_copies c LEFT JOIN copy_transfers t ON t.copy_id = c.copy_id AND t.state = 'in_transit'
            WHERE c.book_id = ? AND (c.status = 'loaned' OR t.transfer_id IS NOT NULL)
        """, (book_id,)).fetchone():
            return jsonify(error="Finish loans and transfers before withdrawing this title."), 409
        conn.execute("UPDATE book_copies SET status = 'withdrawn' WHERE book_id = ?", (book_id,))
        refresh_title(conn, book_id)
    return jsonify(message="Copies withdrawn.")


@app.post("/borrow")
def borrow_book():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(message="Enter a member ID and accession number."), 400
    member_id = data.get("member_id")
    if "member_label" in data:
        member_id = scanned_id("member", data["member_label"])
        if member_id is None:
            return jsonify(message="Scan a valid library member card."), 400
    copy_id = scanned_id("copy", data.get("copy_label"))
    if "copy_label" in data and copy_id is None:
        return jsonify(message="Scan a valid library copy label."), 400
    institution_id = data.get("institution_id", "")
    accession = data.get("accession", "")
    book_id = data.get("book_id")
    if (not isinstance(institution_id, str) or not isinstance(accession, str)
            or not institution_id.strip() and not str(member_id).isdigit()):
        return jsonify(message="Enter a valid member ID and accession number."), 400

    with closing(get_db_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        member_query = "SELECT * FROM members WHERE "
        if institution_id.strip():
            member = conn.execute(member_query + "institution_id = ?", (institution_id.strip(),)).fetchone()
        else:
            member = conn.execute(member_query + "member_id = ?", (str(member_id),)).fetchone()
        if member is None:
            return jsonify(message="Member ID not found."), 404
        if copy_id is not None:
            copy = conn.execute("SELECT * FROM book_copies WHERE copy_id = ?", (copy_id,)).fetchone()
        elif accession.strip():
            copy = conn.execute(
                "SELECT * FROM book_copies WHERE accession = ?", (accession.strip(),)
            ).fetchone()
        elif str(book_id).isdigit():
            copy = available_copy(conn, str(book_id), member["member_id"])
        else:
            return jsonify(message="Enter a copy accession number."), 400
        try:
            result = check_out(conn, member, copy)
        except CirculationError as exc:
            return jsonify(message=str(exc)), 409
    return jsonify(message="Book borrowed successfully.", **result), 201


@app.post("/return")
def return_book():
    data = request.get_json(silent=True)
    reference = data.get("borrow_id") if isinstance(data, dict) else None
    accession = data.get("accession") if isinstance(data, dict) else None
    copy_id = scanned_id("copy", data.get("copy_label")) if isinstance(data, dict) else None
    if copy_id is None and not str(reference).isdigit() and not (isinstance(accession, str) and accession.strip()):
        return jsonify(message="Enter a loan ID or copy accession number."), 400

    with closing(get_db_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        open_loan = "SELECT l.* FROM borrowing l WHERE l.return_date IS NULL AND l.voided_at IS NULL"
        if copy_id is not None:
            loan = conn.execute(open_loan + " AND l.copy_id = ?", (copy_id,)).fetchone()
        elif isinstance(accession, str) and accession.strip():
            loan = conn.execute(
                open_loan + " AND l.copy_id = (SELECT copy_id FROM book_copies WHERE accession = ?)",
                (accession.strip(),),
            ).fetchone()
        else:
            loan = conn.execute(open_loan + " AND l.borrow_id = ?", (str(reference),)).fetchone()
        if loan is None:
            return jsonify(message="Loan not found or already returned."), 404
        result = check_in(conn, loan)
    return jsonify(message="Book returned successfully.", **result)


@app.route('/api/history', methods=['GET'])
def get_borrowing_history():
    conn = get_db_connection()
    cursor = conn.cursor()

    try:
        # Query to retrieve borrowing history, including return dates
        cursor.execute('''
            SELECT borrow_id, member_id, book_id, borrow_date, return_date, voided_at
            FROM borrowing
            ORDER BY borrow_date DESC
        ''')
        
        # Fetch all rows and convert them to a list of dictionaries
        history_records = cursor.fetchall()
        history_data = [dict(row) for row in history_records]

        return jsonify(history_data), 200

    except sqlite3.Error as e:
        print("Database error:", e)
        return jsonify({"message": "Error retrieving borrowing history"}), 500

    finally:
        conn.close()
# borrowhistory
@app.route('/borrow-history', methods=['GET'])
def borrow_history():
    conn = get_db_connection()
    cursor = conn.cursor()

    cursor.execute("""
        SELECT borrowing.*, book_copies.accession FROM borrowing
        LEFT JOIN book_copies USING (copy_id)
        WHERE borrowing.return_date IS NULL AND borrowing.voided_at IS NULL
        ORDER BY borrow_id DESC
    """)
    borrow_history = cursor.fetchall()
    conn.close()

    return jsonify([dict(borrow) for borrow in borrow_history])
       

     

# Route to get borrowing statistics by month
@app.route('/api/borrowing-stats')
def borrowing_stats():
    conn = get_db_connection()
    cursor = conn.cursor()

    # Query to get borrowing statistics by month
    cursor.execute("""
        SELECT strftime('%Y-%m', borrow_date) AS borrow_month, COUNT(*) AS borrow_count 
        FROM borrowing 
        WHERE voided_at IS NULL
        GROUP BY borrow_month 
        ORDER BY borrow_month
    """)
    stats = cursor.fetchall()
    conn.close()

    # Prepare data in JSON format
    data = {
        "months": [row['borrow_month'] for row in stats],
        "counts": [row['borrow_count'] for row in stats]
    }
    return jsonify(data)

# Route to generate the borrowing chart using Matplotlib
@app.get("/generate_chart")
def generate_chart():
    with closing(get_db_connection()) as conn:
        counts = conn.execute("""
            SELECT strftime('%Y-%m', borrow_date) AS month, COUNT(*) AS count
            FROM borrowing WHERE voided_at IS NULL GROUP BY month ORDER BY month
        """).fetchall()
    figure = Figure(figsize=(8, 4), layout="tight")
    chart = figure.subplots()
    chart.bar([row["month"] for row in counts], [row["count"] for row in counts], color="steelblue")
    chart.set(title="Books borrowed by month", xlabel="Month", ylabel="Loans")
    chart.tick_params(axis="x", labelrotation=45)
    output = BytesIO()
    figure.savefig(output, format="png")
    output.seek(0)
    return send_file(output, mimetype="image/png")


@app.get("/healthz")
def health():
    try:
        with closing(get_db_connection()) as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
        return ("", 204) if version == len(MIGRATIONS) else ("Database is not ready.", 503)
    except sqlite3.Error:
        return "Database is not ready.", 503


@app.route('/api/borrowing-history')
def borrowing_history():
    conn = get_db_connection()
    cursor = conn.cursor()

    # Query for borrowing history
    cursor.execute("""
        SELECT borrow_id, member_id, book_id, borrow_date, return_date, voided_at
        FROM borrowing 
        ORDER BY borrow_date DESC
    """)
    history = cursor.fetchall()
    conn.close()

    # Return the data in JSON format
    return jsonify(history)

# Route to get general stats about the library
@app.route('/api/stats', methods=['GET'])
def get_stats():
    conn = get_db_connection()
    cursor = conn.cursor()

    stats = {}
    try:
        # Query total books
        cursor.execute("SELECT COUNT(*) AS total_books FROM books")
        stats['total_books'] = cursor.fetchone()['total_books']

        # Query total members
        cursor.execute("SELECT COUNT(*) AS total_members FROM members")
        stats['total_members'] = cursor.fetchone()['total_members']

        # Query borrowed books (not returned)
        cursor.execute("SELECT COUNT(*) AS borrowed_books FROM borrowing WHERE return_date IS NULL AND voided_at IS NULL")
        stats['borrowed_books'] = cursor.fetchone()['borrowed_books']

        # Query returned books
        cursor.execute("SELECT COUNT(*) AS returned_books FROM borrowing WHERE return_date IS NOT NULL")
        stats['returned_books'] = cursor.fetchone()['returned_books']

        return jsonify(stats), 200
    except Exception as e:
        print("Error fetching stats:", e)
        return jsonify({"error": "Failed to fetch stats"}), 500
    finally:
        conn.close()
        
@app.route('/feehistory', methods=['GET'])
def get_feehistory():
    with closing(get_db_connection()) as conn:
        fees = conn.execute("""
            SELECT f.*, charge_cents / 100.0 AS fees, waived_at IS NOT NULL AS waived
            FROM fine_balances f ORDER BY f.date DESC
        """).fetchall()
    return jsonify([dict(row) for row in fees]), 200


if __name__ == "__main__":
    app.run()
