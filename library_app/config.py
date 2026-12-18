"""Application configuration loaded from environment variables."""

import os
from secrets import token_hex

from .database import DEFAULT_DATABASE


def default_config():
    """Return the runtime configuration for the Flask application."""
    return {
        "DATABASE": os.environ.get("LIBRARY_DATABASE") or DEFAULT_DATABASE,
        "SECRET_KEY": os.environ.get("LIBRARY_SECRET_KEY") or token_hex(32),
        "SESSION_COOKIE_HTTPONLY": True,
        "SESSION_COOKIE_SAMESITE": "Lax",
        "SESSION_COOKIE_SECURE": os.environ.get("LIBRARY_SECURE_COOKIE") == "1",
        "PERMANENT_SESSION_LIFETIME": 8 * 60 * 60,
        "MAX_CONTENT_LENGTH": 2 * 1024 * 1024,
    }
