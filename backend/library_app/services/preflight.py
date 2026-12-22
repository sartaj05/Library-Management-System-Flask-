"""Non-mutating deployment checks used before releasing a build."""

import os
from contextlib import closing
from urllib.parse import urlsplit

from ..database import MIGRATIONS, connect_db
from ..queue import queue_status
from ..repositories.library import schema_version


def run_preflight(config):
    environment = str(config.get("ENVIRONMENT", "development"))
    production = environment == "production"
    checks = []

    def check(name, ok, message, blocking=production):
        checks.append({"name": name, "ok": bool(ok), "blocking": bool(blocking), "message": message})

    try:
        with closing(connect_db(config["DATABASE"])) as conn:
            version = schema_version(conn)
            conn.execute("SELECT 1").fetchone()
        check("database", version == len(MIGRATIONS), f"schema version {version}/{len(MIGRATIONS)}")
    except Exception as exc:
        check("database", False, f"database unavailable: {type(exc).__name__}")

    secret = os.environ.get("LIBRARY_SECRET_KEY", "")
    check("secret_key", len(secret) >= 32, "configured" if secret else "LIBRARY_SECRET_KEY is missing", blocking=production)
    check("secure_cookie", not production or bool(config.get("SESSION_COOKIE_SECURE")), "secure session cookies enabled", blocking=production)

    backup_key = os.environ.get("LIBRARY_BACKUP_KEY", "")
    check("backup_key", not production or bool(backup_key), "backup encryption key configured" if backup_key else "LIBRARY_BACKUP_KEY is missing", blocking=production)

    oidc_values = [os.environ.get(f"LIBRARY_OIDC_{name}", "") for name in ("ISSUER", "CLIENT_ID", "CLIENT_SECRET", "CALLBACK")]
    check("oidc", not any(oidc_values) or all(oidc_values), "disabled" if not any(oidc_values) else "all OIDC settings are present")

    origin = str(config.get("WEBAUTHN_ORIGIN", ""))
    origin_is_https = urlsplit(origin).scheme == "https"
    check("webauthn_origin", not production or origin_is_https, origin or "WebAuthn origin is missing", blocking=production)

    trusted_hosts = config.get("TRUSTED_HOSTS") or []
    check(
        "trusted_hosts",
        not production or bool(trusted_hosts),
        "configured" if trusted_hosts else "LIBRARY_TRUSTED_HOSTS is missing",
        blocking=production,
    )

    redis = queue_status()
    check("redis", not redis["configured"] or redis["available"], "disabled" if not redis["configured"] else ("available" if redis["available"] else "configured but unavailable"), blocking=False)

    ready = all(item["ok"] for item in checks if item["blocking"])
    return {"status": "ready" if ready else "not_ready", "environment": environment, "checks": checks}
