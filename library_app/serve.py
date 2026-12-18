import os

from waitress import serve

from .app import app
from .database import create_tables


def main():
    secret = os.environ.get("LIBRARY_SECRET_KEY", "")
    if len(secret) < 32:
        raise SystemExit("Set LIBRARY_SECRET_KEY to at least 32 random characters.")
    create_tables(app.config["DATABASE"])
    serve(
        app,
        host=os.environ.get("LIBRARY_HOST", "127.0.0.1"),
        port=int(os.environ.get("LIBRARY_PORT", "8000")),
        max_request_body_size=app.config["MAX_CONTENT_LENGTH"],
    )


if __name__ == "__main__":
    main()
