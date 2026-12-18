"""Canonical WSGI entry point for process managers and deployment tools."""

from library_app.app import app

__all__ = ["app"]
