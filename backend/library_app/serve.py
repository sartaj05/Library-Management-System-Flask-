import os

from waitress import serve

from .app import app
from .database import create_tables
from .services.preflight import run_preflight


def production_preflight_error(config):
    """Return a readable startup error when production checks are blocking."""
    if config.get("ENVIRONMENT") != "production":
        return None
    result = run_preflight(config)
    failed = [item for item in result["checks"] if item["blocking"] and not item["ok"]]
    if not failed:
        return None
    details = "; ".join(f"{item['name']}: {item['message']}" for item in failed)
    return f"Production preflight failed: {details}"


def main():
    secret = os.environ.get("LIBRARY_SECRET_KEY", "")
    if len(secret) < 32:
        raise SystemExit("Set LIBRARY_SECRET_KEY to at least 32 random characters.")
    create_tables(app.config["DATABASE"])
    startup_error = production_preflight_error(app.config)
    if startup_error:
        raise SystemExit(startup_error)
    serve(
        app,
        host=os.environ.get("LIBRARY_HOST", "127.0.0.1"),
        port=int(os.environ.get("LIBRARY_PORT", "8000")),
        max_request_body_size=app.config["MAX_CONTENT_LENGTH"],
    )


if __name__ == "__main__":
    main()
