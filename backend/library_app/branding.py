"""Institution branding storage and validation."""

import re
import sqlite3
from contextlib import closing
from urllib.parse import urlsplit

from .database import connect_db

DEFAULT_BRANDING = {
    "name": "Library staff",
    "logo_url": "",
    "primary_color": "#245b7a",
    "accent_color": "#ffbf47",
}
HEX_COLOR = re.compile(r"^#[0-9A-Fa-f]{6}$")


def validate_branding(name, logo_url, primary_color, accent_color):
    name = str(name).strip()
    logo_url = str(logo_url).strip()
    if not 1 <= len(name) <= 120:
        raise ValueError("Enter an institution name of 1 to 120 characters.")
    if logo_url:
        parts = urlsplit(logo_url)
        if parts.scheme != "https" or not parts.netloc or parts.username or parts.password or parts.query or parts.fragment:
            raise ValueError("Logo URL must be an HTTPS URL without credentials or query strings.")
    if not HEX_COLOR.fullmatch(str(primary_color)) or not HEX_COLOR.fullmatch(str(accent_color)):
        raise ValueError("Colors must use six-digit hexadecimal values such as #245b7a.")
    return {"name": name, "logo_url": logo_url, "primary_color": primary_color, "accent_color": accent_color}


def get_branding(path):
    try:
        with closing(connect_db(path)) as conn:
            row = conn.execute("SELECT name, logo_url, primary_color, accent_color FROM institution_branding WHERE branding_id = 1").fetchone()
    except sqlite3.Error:
        row = None
    return dict(row) if row else DEFAULT_BRANDING.copy()
