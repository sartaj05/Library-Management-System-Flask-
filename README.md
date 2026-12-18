# Library Management System

This Library Management System is a Python and Flask-based web application designed to help manage books, members, and borrowing records. It includes features for book and member management, borrowing and returning records, late fee calculations, and data visualization.

*Project Overview
The Library Management System streamlines library operations by automating book and member management, tracking borrowing and returning activities, and calculating late fees. The system also offers data visualization for insights on library trends.

*Features
Book Management: Add, update, delete books with validation to prevent duplicate entries.
Member Management: Register new members, remove, and view member details.
Borrow and Return Books: Record borrowing and return transactions, with late fees applied automatically.
Search and Filter: Search books by title or author.
Data Visualization: Graphical data on borrowing trends using Matplotlib.
Responsive UI: User-friendly design with HTML, CSS, JavaScript, and Bootstrap.


**Requirements
Make sure you have the following installed:

Python 3.8+
Flask for the backend
SQLite as the database
Matplotlib for data visualization
HTML, CSS, JavaScript, and Bootstrap for frontend


**Sign in with the administrator account you created. Administrators can add librarians from **Staff accounts**. Previously registered accounts start inactive and can be reactivated with a new password using `create-staff --reset`.

Usage
Access the Application:

Open a web browser and go to http://127.0.0.1:5000.
Manage Books:

Add, update, or delete books in the library with validation to avoid duplicates.
Manage Members:

Register or remove members as needed.
Borrow and Return Books:

Record borrowing and returning of books.
Late fees are calculated at $1 per day after the due date.
Search and View Data:

Search books by title or author.
View borrowing trends and data visualizations.






## Run locally

```sh
git clone https://github.com/sartaj05/Library-Management-System-Flask-.git
cd Library-Management-System-Flask-
python -m venv .venv
```

Activate the environment with `.\.venv\Scripts\Activate.ps1` in PowerShell or
`source .venv/bin/activate` on macOS or Linux. Then run these commands from the
repository root.

```sh
python -m pip install -r requirements.txt
python -m flask --app app init-db
python -m flask --app app create-staff
python -m flask --app app run
```

Usage
Access the Application:

Open a web browser and go to http://127.0.0.1:5000.
Manage Books:

Add, update, or delete books in the library with validation to avoid duplicates.
Manage Members:

Register or remove members as needed.
Borrow and Return Books:

Record borrowing and returning of books.
Late fees are calculated at $1 per day after the due date.
Search and View Data:

Search books by title or author.
View borrowing trends and data visualizations.
Rules and Conditions
Adding Books: Book names must be unique. Attempting to add a duplicate book will show a validation error.
Member Registration: Each member has a unique member ID.
Borrowing and Returning Books: Late fees are automatically calculated if a book is returned late at a rate of $1 per day.
Data Visualization: The application uses Matplotlib to show borrowing patterns and other insights.
Responsive Design: The interface is mobile-friendly and adapts to different screen sizes.


Run the Project
