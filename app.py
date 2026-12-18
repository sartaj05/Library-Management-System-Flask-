import os
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta
from secrets import token_hex

from flask import Flask, jsonify, render_template, request, send_from_directory
import matplotlib.pyplot as plt

from catalog import catalog, insert_copy
from circulation import circulation, record_event
from database import DEFAULT_DATABASE, connect_db
from imports import imports
from staff import register_staff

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
app.register_blueprint(catalog)
app.register_blueprint(circulation)
app.register_blueprint(imports)


def get_db_connection():
    return connect_db(app.config["DATABASE"])


def calculate_late_fee(due_date, return_date, daily_fee_cents):
    if not due_date:
        return 0
    days_overdue = (date.fromisoformat(return_date[:10]) - date.fromisoformat(due_date)).days
    return max(0, days_overdue) * daily_fee_cents / 100


# Example route for homepage
@app.route('/index')
def index():
    return render_template('index.html')
@app.route('/addBook')
def addbook():
    return render_template('add-book.html')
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
    if not title or not author or not 0 <= copies <= 1000:
        return jsonify(error="Enter a title, author, and a copy count between 0 and 1000."), 400

    with closing(get_db_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM books WHERE title = ? COLLATE NOCASE AND author = ? COLLATE NOCASE", (title, author)).fetchone():
            return jsonify(error="This title and author are already in the catalog."), 409
        book_id = conn.execute(
            "INSERT INTO books (title, author, available_copies) VALUES (?, ?, ?)",
            (title, author, copies),
        ).lastrowid
        for number in range(1, copies + 1):
            initial = f"BOOK-{book_id}-{number:03d}"
            accession = initial
            suffix = 1
            while conn.execute("SELECT 1 FROM book_copies WHERE accession = ?", (accession,)).fetchone():
                accession = f"{initial}-{suffix}"
                suffix += 1
            insert_copy(conn, book_id, accession, "")
    return jsonify(message="Book added successfully"), 200


@app.get("/books")
def get_books():
    with closing(get_db_connection()) as conn:
        books = conn.execute("""
            SELECT b.book_id AS id, b.title, b.author,
                   COUNT(CASE WHEN c.status = 'available' THEN 1 END) AS availableCopies,
                   COUNT(CASE WHEN c.status <> 'withdrawn' THEN 1 END) AS totalCopies
            FROM books b LEFT JOIN book_copies c ON c.book_id = b.book_id
            GROUP BY b.book_id ORDER BY b.title, b.author
        """).fetchall()
    return jsonify([dict(book) for book in books])


@app.delete("/removebook/<int:book_id>")
def remove_book(book_id):
    with closing(get_db_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM book_copies WHERE book_id = ? AND status = 'loaned'", (book_id,)).fetchone():
            return jsonify(error="Return the loaned copies before withdrawing this title."), 409
        conn.execute("UPDATE book_copies SET status = 'withdrawn' WHERE book_id = ?", (book_id,))
    return jsonify(message="Copies withdrawn.")


# add members  
@app.route('/addmember', methods=['POST'])
def add_member():
    name = request.form.get('memberName')
    email = request.form.get('memberEmail')
    member_type = request.form.get("member_type", "general")
    if member_type not in ("general", "student", "staff"):
        return jsonify(error="Choose a valid member type."), 400

    try:
        # Check if the email already exists in the database
        conn = get_db_connection()
        existing_member = conn.execute('SELECT * FROM members WHERE email = ?', (email,)).fetchone()
        
        if existing_member:
            conn.close()
            return jsonify({'error': 'Member with this email already exists'}), 409  # Conflict status
        
        # If email doesn't exist, proceed to add the member
        conn.execute('INSERT INTO members (name, email, member_type) VALUES (?, ?, ?)', (name, email, member_type))
        conn.commit()
        conn.close()

        return jsonify({'message': 'Member added successfully'}), 201

    except Exception as e:
        print(f'Error adding member: {e}')
        return jsonify({'error': 'Error adding member'}), 500




@app.route('/members', methods=['GET'])
def get_members():
    conn = get_db_connection()
    members = conn.execute('SELECT * FROM members').fetchall()
    conn.close()

    return jsonify([dict(row) for row in members]), 200

@app.route('/removemember/<int:member_id>', methods=['DELETE'])
def remove_member(member_id):
    conn = get_db_connection()
    try:
        conn.execute('DELETE FROM members WHERE member_id = ?', (member_id,))
        conn.commit()
        return jsonify({'message': 'Member removed successfully'}), 200
    except Exception as e:
        print(f'Error removing member: {e}')
        return jsonify({'error': 'Error removing member'}), 500
    finally:
        conn.close()


@app.post("/borrow")
def borrow_book():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(message="Enter a member ID and accession number."), 400
    member_id = data.get("member_id")
    accession = data.get("accession", "")
    book_id = data.get("book_id")
    if not str(member_id).isdigit() or not isinstance(accession, str):
        return jsonify(message="Enter a valid member ID and accession number."), 400

    with closing(get_db_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        policy = conn.execute("""
            SELECT p.* FROM members m JOIN loan_policies p USING (member_type)
            WHERE m.member_id = ?
        """, (str(member_id),)).fetchone()
        if policy is None:
            return jsonify(message="Member ID not found."), 404
        open_loans = conn.execute("""
            SELECT COUNT(*) FROM borrowing
            WHERE member_id = ? AND return_date IS NULL AND voided_at IS NULL
        """, (str(member_id),)).fetchone()[0]
        if open_loans >= policy["loan_limit"]:
            return jsonify(message="This member has reached their open loan limit."), 409
        if accession.strip():
            copy = conn.execute(
                "SELECT * FROM book_copies WHERE accession = ?", (accession.strip(),)
            ).fetchone()
        elif str(book_id).isdigit():
            copy = conn.execute(
                "SELECT * FROM book_copies WHERE book_id = ? AND status = 'available' ORDER BY copy_id LIMIT 1",
                (str(book_id),),
            ).fetchone()
        else:
            return jsonify(message="Enter a copy accession number."), 400
        if copy is None or copy["status"] != "available":
            return jsonify(message="This copy is unavailable."), 409
        now = datetime.now()
        due_date = (now.date() + timedelta(days=policy["loan_days"])).isoformat()
        loan = conn.execute("""
            INSERT INTO borrowing (member_id, book_id, copy_id, borrow_date,
                                   due_date, loan_days, renewal_limit, daily_fee_cents)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            str(member_id), copy["book_id"], copy["copy_id"], now.isoformat(sep=" ", timespec="seconds"),
            due_date, policy["loan_days"], policy["renewal_limit"], policy["daily_fee_cents"],
        ))
        conn.execute("UPDATE book_copies SET status = 'loaned' WHERE copy_id = ?", (copy["copy_id"],))
        record_event(conn, loan.lastrowid, "Checked out")
    return jsonify(message="Book borrowed successfully.", borrow_id=loan.lastrowid, accession=copy["accession"], due_date=due_date), 201


@app.post("/return")
def return_book():
    data = request.get_json(silent=True)
    reference = data.get("borrow_id") if isinstance(data, dict) else None
    accession = data.get("accession") if isinstance(data, dict) else None
    if not str(reference).isdigit() and not (isinstance(accession, str) and accession.strip()):
        return jsonify(message="Enter a loan ID or copy accession number."), 400

    return_date = datetime.now().isoformat(sep=" ", timespec="seconds")
    with closing(get_db_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        open_loan = "SELECT l.* FROM borrowing l WHERE l.return_date IS NULL AND l.voided_at IS NULL"
        if isinstance(accession, str) and accession.strip():
            loan = conn.execute(
                open_loan + " AND l.copy_id = (SELECT copy_id FROM book_copies WHERE accession = ?)",
                (accession.strip(),),
            ).fetchone()
        else:
            loan = conn.execute(open_loan + " AND l.borrow_id = ?", (str(reference),)).fetchone()
        if loan is None:
            return jsonify(message="Loan not found or already returned."), 404
        borrow_id = loan["borrow_id"]
        late_fee = calculate_late_fee(loan["due_date"], return_date, loan["daily_fee_cents"])
        conn.execute("UPDATE borrowing SET return_date = ? WHERE borrow_id = ?", (return_date, borrow_id))
        if loan["copy_id"] is not None:
            conn.execute("UPDATE book_copies SET status = 'available' WHERE copy_id = ?", (loan["copy_id"],))
        if late_fee:
            conn.execute("INSERT INTO latefee (borrow_id, date, fees) VALUES (?, ?, ?)", (borrow_id, return_date, late_fee))
        record_event(conn, borrow_id, "Returned")
    return jsonify(message="Book returned successfully.", borrow_date=loan["borrow_date"], return_date=return_date, late_fee=late_fee)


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
@app.route('/generate_chart')
def generate_chart():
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

    # Prepare data for the chart
    months = [row['borrow_month'] for row in stats]
    borrow_counts = [row['borrow_count'] for row in stats]

    # Create a bar chart using Matplotlib
    plt.bar(months, borrow_counts, color='skyblue')
    plt.title('Books Borrowed per Month')
    plt.xlabel('Months')
    plt.ylabel('Number of Books Borrowed')
    plt.xticks(rotation=45)
    plt.tight_layout()

    # Save the plot as an image in the static folder
    chart_path = os.path.join('static', 'charts', 'borrowed_books.png')
    plt.savefig(chart_path)
    plt.close()  # Close the plot to free up memory

    return render_template('history.html', chart_path=chart_path)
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

# Route to serve the static chart image
@app.route('/static/<path:path>')
def send_static(path):
    return send_from_directory('static', path)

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
    conn = get_db_connection()
    fees = conn.execute('SELECT * FROM latefee').fetchall()
    conn.close()
    
    return jsonify([dict(row) for row in fees]), 200


if __name__ == "__main__":
    app.run()
