"""Compatibility entry point for Flask and existing local commands."""

from library_app.app import app

__all__ = ["app"]


if __name__ == "__main__":
    app.run()
