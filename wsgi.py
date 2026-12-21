"""Compatibility WSGI entry point for process managers and deployment tools."""

from backend.wsgi import app

__all__ = ["app"]
