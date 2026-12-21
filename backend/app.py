"""Canonical backend application entry point."""

from .library_app.app import app, create_app

__all__ = ["app", "create_app"]
