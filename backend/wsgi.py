"""Canonical backend WSGI entry point."""

from .library_app.app import app

__all__ = ["app"]
