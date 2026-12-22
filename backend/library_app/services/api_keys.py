"""Create and validate hashed API credentials for integrations."""

import hashlib
from datetime import datetime, timedelta, timezone
from secrets import token_urlsafe


API_SCOPES = {
    "catalog:read": "Catalog and book records",
    "members:read": "Member records",
    "history:read": "Borrowing history",
    "stats:read": "Library statistics",
}


def key_hash(raw_key):
    return hashlib.sha256((raw_key or "").encode("utf-8")).hexdigest()


def create_api_key(conn, staff_id, name, scopes, expires_days=0):
    name = (name or "").strip()[:80]
    selected = sorted(set(scopes or ()) & set(API_SCOPES))
    if not 2 <= len(name) <= 80:
        raise ValueError("Enter an API key name between 2 and 80 characters.")
    if not selected:
        raise ValueError("Choose at least one API scope.")
    try:
        expires_days = int(expires_days or 0)
    except (TypeError, ValueError):
        raise ValueError("Choose an expiry between 0 and 3650 days.")
    if not 0 <= expires_days <= 3650:
        raise ValueError("Choose an expiry between 0 and 3650 days.")
    raw_key = f"lm_live_{token_urlsafe(32)}"
    expires_at = None
    if expires_days:
        expires_at = (datetime.now(timezone.utc) + timedelta(days=expires_days)).isoformat()
    created = conn.execute(
        """INSERT INTO api_keys (staff_id, name, key_prefix, key_hash, scopes, expires_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (staff_id, name, raw_key[:16], key_hash(raw_key), ",".join(selected), expires_at),
    )
    return raw_key, created.lastrowid


def authenticate_api_key(conn, raw_key, required_scope=None):
    if not isinstance(raw_key, str) or not raw_key.startswith("lm_live_"):
        return None, "missing"
    row = conn.execute(
        """SELECT k.*, u.username, u.active AS staff_active
           FROM api_keys k JOIN users u ON u.user_id = k.staff_id
           WHERE k.key_hash = ? AND k.revoked_at IS NULL""",
        (key_hash(raw_key),),
    ).fetchone()
    if row is None:
        return None, "invalid"
    if not row["staff_active"]:
        return None, "inactive"
    if row["expires_at"]:
        try:
            expires_at = datetime.fromisoformat(row["expires_at"].replace("Z", "+00:00"))
        except ValueError:
            expires_at = datetime.now(timezone.utc)
        if expires_at <= datetime.now(timezone.utc):
            return None, "expired"
    if required_scope and required_scope not in (row["scopes"] or "").split(","):
        return row, "scope"
    conn.execute("UPDATE api_keys SET last_used_at = CURRENT_TIMESTAMP WHERE api_key_id = ?", (row["api_key_id"],))
    return row, None
